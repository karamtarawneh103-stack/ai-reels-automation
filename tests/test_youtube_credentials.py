from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from workers.youtube_credentials import (
    YOUTUBE_UPLOAD_SCOPE,
    YouTubeCredentialError,
    load_youtube_credential,
)

OWNER = "00000000-0000-4000-8000-000000000001"


class FakeVault:
    def decrypt(self, value):
        return "plain:" + value

    def encrypt(self, value):
        return "encrypted:" + value


class FakeRepository:
    def __init__(self, row):
        self.row = dict(row)
        self.updates = []

    def get_youtube_credentials(self, owner):
        assert owner == OWNER
        return [dict(self.row)]

    def update_youtube_credentials(self, owner, connection_id, **kwargs):
        self.updates.append((owner, connection_id, kwargs))
        self.row.update(kwargs)
        return True


def connection(expiry):
    return {
        "id": "connection-1",
        "platform": "youtube",
        "external_account_id": "UC-channel",
        "account_name": "HT STUDIO DESIGN",
        "connection_status": "connected",
        "access_token_ciphertext": "access-cipher",
        "refresh_token_ciphertext": "refresh-cipher",
        "token_expires_at": expiry,
        "granted_scopes": [YOUTUBE_UPLOAD_SCOPE],
    }


class YouTubeWorkerCredentialTests(unittest.TestCase):
    def test_loads_owner_scoped_encrypted_youtube_token_without_refresh(self):
        repo = FakeRepository(connection((datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()))
        credential = load_youtube_credential(repo, OWNER, allowed_owner_ids=[OWNER], vault=FakeVault())
        self.assertEqual(credential.access_token, "plain:access-cipher")
        self.assertEqual(credential.external_account_id, "UC-channel")
        self.assertEqual(repo.updates, [])
        self.assertNotIn("plain:access-cipher", repr(credential))

    def test_expired_token_is_refreshed_encrypted_and_persisted(self):
        repo = FakeRepository(connection("2020-01-01T00:00:00+00:00"))
        refreshed = {
            "access_token": "fresh-access",
            "token_expires_at": "2099-01-01T00:00:00+00:00",
        }
        with patch("workers.youtube_credentials.load_provider_config", return_value=object()) as config, patch(
            "workers.youtube_credentials.refresh_youtube_access_token",
            new=AsyncMock(return_value=refreshed),
        ) as refresh:
            credential = load_youtube_credential(
                repo, OWNER, allowed_owner_ids=[OWNER], vault=FakeVault()
            )
        config.assert_called_once_with("youtube")
        refresh.assert_awaited_once()
        self.assertEqual(credential.access_token, "fresh-access")
        self.assertEqual(repo.updates[0][0:2], (OWNER, "connection-1"))
        self.assertEqual(repo.updates[0][2]["access_token_ciphertext"], "encrypted:fresh-access")
        self.assertEqual(repo.updates[0][2]["token_expires_at"], refreshed["token_expires_at"])

    def test_missing_upload_scope_fails_closed(self):
        row = connection("2099-01-01T00:00:00+00:00")
        row["granted_scopes"] = ["openid"]
        with self.assertRaises(YouTubeCredentialError) as raised:
            load_youtube_credential(FakeRepository(row), OWNER, allowed_owner_ids=[OWNER], vault=FakeVault())
        self.assertEqual(raised.exception.error_code, "youtube_upload_scope_missing")

    def test_owner_mismatch_fails_before_repository_read(self):
        class NoReadRepository:
            def get_youtube_credentials(self, _owner):
                raise AssertionError("must not read another owner's credentials")
        with self.assertRaises(YouTubeCredentialError) as raised:
            load_youtube_credential(
                NoReadRepository(), OWNER,
                allowed_owner_ids=["11111111-1111-4111-8111-111111111111"],
                vault=FakeVault(),
            )
        self.assertEqual(raised.exception.error_code, "owner_not_allowed")



    def test_scheduled_youtube_live_factory_uses_worker_credential_loader(self):
        from types import SimpleNamespace
        from workers.publishers.factory import build_publish_handlers

        fake_credential = SimpleNamespace(access_token="worker-live-token")
        schedule = {
            "owner_user_id": OWNER,
            "target_key": "youtube_video_publish",
            "enabled": True,
            "execution_mode": "live",
            "require_approval": True,
            "timezone": "Asia/Amman",
        }
        job = {
            "target_key": "youtube_video_publish",
            "execution_mode": "live",
            "_schedule_rows": [schedule],
            "payload": {"title": "Scheduled video"},
            "video_bytes": b"video",
            "mime_type": "video/mp4",
            "user_confirmed": True,
        }
        with patch(
            "workers.publishers.factory.load_youtube_credential",
            return_value=fake_credential,
        ) as loader, patch(
            "workers.publishers.factory.YouTubePublisher"
        ) as publisher_class:
            publisher = publisher_class.return_value
            publisher.publish_video = AsyncMock(return_value={"status": "published"})
            handler = build_publish_handlers(
                object(), OWNER, allowed_owner_ids=[OWNER]
            )["youtube_video_publish"]
            result = handler(job)
        loader.assert_called_once()
        self.assertEqual(publisher_class.call_args.args[0](), "worker-live-token")
        self.assertEqual(publisher_class.call_args.kwargs["execution_mode"], "live")
        self.assertEqual(result["status"], "published")

    def test_youtube_dry_run_does_not_load_live_credentials(self):
        from workers.publishers.factory import build_publish_handlers

        with patch("workers.publishers.factory.load_youtube_credential") as loader, patch(
            "workers.publishers.factory.YouTubePublisher"
        ) as publisher_class:
            publisher = publisher_class.return_value
            publisher.publish_video = AsyncMock(return_value={"status": "dry_run_completed"})
            handler = build_publish_handlers(
                object(), OWNER, allowed_owner_ids=[OWNER]
            )["youtube_video_publish"]
            result = handler({
                "target_key": "youtube_video_publish",
                "execution_mode": "dry_run",
                "payload": {"title": "Dry run"},
                "video_bytes": b"video",
            })
        loader.assert_not_called()
        self.assertEqual(publisher_class.call_args.kwargs["execution_mode"], "dry_run")
        self.assertEqual(result["status"], "dry_run_completed")

    def test_scheduled_youtube_live_downloads_media_and_normalizes_runner_result(self):
        from types import SimpleNamespace
        from workers.publishers.factory import build_publish_handlers

        fake_credential = SimpleNamespace(access_token="worker-live-token")
        downloaded = []

        class FakeRepo:
            def download_media_asset(self, owner_id, asset_id):
                downloaded.append((owner_id, asset_id))
                return {"content": b"mp4-bytes", "mime_type": "video/mp4", "filename": "reel.mp4"}

        schedule = {
            "owner_user_id": OWNER,
            "target_key": "youtube_video_publish",
            "enabled": True,
            "execution_mode": "live",
            "require_approval": True,
            "timezone": "Asia/Amman",
        }
        job = {
            "target_key": "youtube_video_publish",
            "execution_mode": "live",
            "_schedule_rows": [schedule],
            "payload": {"title": "Scheduled YouTube video"},
            "media_asset_id": "asset-123",
            "approval_id": "approval-456",
        }
        with patch(
            "workers.publishers.factory.load_youtube_credential",
            return_value=fake_credential,
        ), patch("workers.publishers.factory.YouTubePublisher") as publisher_class:
            publisher = publisher_class.return_value
            publisher.publish_video = AsyncMock(return_value={
                "status": "uploaded",
                "platform": "youtube",
                "external_id": "yt-vid-99",
                "url": "https://www.youtube.com/watch?v=yt-vid-99",
            })
            handler = build_publish_handlers(
                FakeRepo(), OWNER, allowed_owner_ids=[OWNER]
            )["youtube_video_publish"]
            result = handler(job)

        self.assertEqual(downloaded, [(OWNER, "asset-123")])
        self.assertEqual(publisher.publish_video.await_args.kwargs["video_bytes"], b"mp4-bytes")
        self.assertTrue(publisher.publish_video.await_args.kwargs["user_confirmed"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["platform_media_id"], "yt-vid-99")
        self.assertEqual(result["platform_post_url"], "https://www.youtube.com/watch?v=yt-vid-99")

    def test_scheduled_youtube_live_maps_youtube_publish_error_to_publisher_error(self):
        from types import SimpleNamespace
        from workers.publishers.common import PublisherError
        from workers.publishers.factory import build_publish_handlers
        from workers.publishers.youtube_publisher import YouTubePublishError

        fake_credential = SimpleNamespace(access_token="worker-live-token")
        schedule = {
            "owner_user_id": OWNER,
            "target_key": "youtube_video_publish",
            "enabled": True,
            "execution_mode": "live",
            "require_approval": True,
            "timezone": "Asia/Amman",
        }
        job = {
            "target_key": "youtube_video_publish",
            "execution_mode": "live",
            "_schedule_rows": [schedule],
            "payload": {"title": "Scheduled YouTube video"},
            "video_bytes": b"mp4-bytes",
            "approval_id": "approval-456",
        }
        with patch(
            "workers.publishers.factory.load_youtube_credential",
            return_value=fake_credential,
        ), patch("workers.publishers.factory.YouTubePublisher") as publisher_class:
            publisher = publisher_class.return_value
            publisher.publish_video = AsyncMock(
                side_effect=YouTubePublishError("quotaExceeded", "Quota exceeded.", retryable=True)
            )
            handler = build_publish_handlers(
                object(), OWNER, allowed_owner_ids=[OWNER]
            )["youtube_video_publish"]
            with self.assertRaises(PublisherError) as raised:
                handler(job)
        self.assertEqual(raised.exception.error_code, "quota_exceeded")
        self.assertTrue(raised.exception.retryable)

if __name__ == "__main__":
    unittest.main()
