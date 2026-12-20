"""Unit tests for content_utils, youtube_auth, emergency_stop, and YouTubePublisher."""
from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from control_api.content_utils import normalize_post_metrics, strip_legacy_credits
from control_api.emergency_stop import EmergencyStopError, pause_all_schedules
from control_api.oauth_providers import OAuthProviderConfig
from control_api.youtube_auth import (
    YouTubeTokenRefreshError,
    is_token_expiring,
    refresh_youtube_access_token,
)
from workers.publishers.youtube_publisher import (
    YouTubePublishError,
    YouTubePublisher,
    validate_youtube_payload,
)


class ContentUtilsTests(unittest.TestCase):
    def test_strip_legacy_credits_removes_pixabay_block(self):
        raw = (
            "حماية بياناتك الرقمية\n\n"
            "Footage credits:\n"
            "KIMDAEJEUNG — Pixabay video 383822: https://pixabay.com/videos/id-383822/ (Pixabay Content License)"
        )
        cleaned = strip_legacy_credits(raw)
        self.assertEqual(cleaned, "حماية بياناتك الرقمية")

    def test_normalize_post_metrics_distinguishes_zero_from_none(self):
        fb = normalize_post_metrics("facebook", {"reactions": {"summary": {"total_count": 0}}, "comments": {}})
        self.assertEqual(fb["like_count"], 0)
        self.assertIsNone(fb["comments_count"])
        self.assertIsNone(fb["view_count"])

        yt = normalize_post_metrics("youtube", {"statistics": {"viewCount": "125", "likeCount": "0"}})
        self.assertEqual(yt["view_count"], 125)
        self.assertEqual(yt["like_count"], 0)
        self.assertIsNone(yt["comments_count"])


class YouTubeAuthTests(unittest.TestCase):
    def test_is_token_expiring_handles_missing_and_soon_expiry(self):
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(is_token_expiring(None, now=now))
        self.assertTrue(is_token_expiring("2026-12-20T12:02:00+00:00", now=now, buffer_seconds=300))
        self.assertFalse(is_token_expiring("2026-12-20T12:30:00+00:00", now=now, buffer_seconds=300))

    def test_refresh_requires_refresh_token(self):
        cfg = OAuthProviderConfig("youtube", "cid", "csec", "https://example.com/cb")
        with self.assertRaises(YouTubeTokenRefreshError) as ctx:
            asyncio.run(refresh_youtube_access_token(cfg, refresh_token=None))
        self.assertEqual(ctx.exception.error_code, "missing_refresh_token")

    def test_refresh_success_returns_whitelisted_fields(self):
        cfg = OAuthProviderConfig("youtube", "cid", "csec", "https://example.com/cb")
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"access_token": "new-tok", "expires_in": 3600, "scope": "youtube.upload", "extra": "drop"}
        client = MagicMock()
        client.post = AsyncMock(return_value=resp)
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        result = asyncio.run(refresh_youtube_access_token(cfg, refresh_token="rtok", client=client, now=now))
        self.assertEqual(result["access_token"], "new-tok")
        self.assertNotIn("extra", result)
        self.assertEqual(result["token_expires_at"], "2026-12-20T13:00:00+00:00")

    def test_refresh_invalid_grant_is_not_retryable(self):
        cfg = OAuthProviderConfig("youtube", "cid", "csec", "https://example.com/cb")
        resp = MagicMock(status_code=400)
        resp.json.return_value = {"error": "invalid_grant"}
        client = MagicMock()
        client.post = AsyncMock(return_value=resp)
        with self.assertRaises(YouTubeTokenRefreshError) as ctx:
            asyncio.run(refresh_youtube_access_token(cfg, refresh_token="bad", client=client))
        self.assertEqual(ctx.exception.error_code, "invalid_grant")
        self.assertFalse(ctx.exception.retryable)


class EmergencyStopTests(unittest.TestCase):
    def test_unauthorized_owner_rejected(self):
        repo = MagicMock()
        with self.assertRaises(EmergencyStopError):
            pause_all_schedules(
                repo,
                "11111111-1111-1111-1111-111111111111",
                allowed_owner_ids=["b969d0e5-035d-40db-a38f-3e3dda783936"],
            )

    def test_disables_only_enabled_schedules(self):
        owner = "b969d0e5-035d-40db-a38f-3e3dda783936"
        repo = MagicMock()
        repo.list_schedules.return_value = [
            {"target_key": "facebook_news_publish", "enabled": True, "execution_mode": "dry_run", "approval_mode": "manual", "timezone": "Asia/Amman", "schedule_slots": []},
            {"target_key": "instagram_reels_publish", "enabled": False, "execution_mode": "dry_run", "approval_mode": "manual", "timezone": "Asia/Amman", "schedule_slots": []},
        ]
        result = pause_all_schedules(repo, owner, allowed_owner_ids=[owner])
        self.assertEqual(result["disabled_count"], 1)
        self.assertEqual(result["already_disabled"], 1)
        self.assertEqual(result["disabled_targets"], ["facebook_news_publish"])
        saved_arg = repo.save_schedule.call_args.args[0]
        self.assertFalse(saved_arg["p_enabled"])
        self.assertTrue(saved_arg["p_require_approval"])


class YouTubePublisherTests(unittest.TestCase):
    def test_publish_at_requires_private_and_future_time(self):
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        future = (now + timedelta(hours=2)).isoformat()
        with self.assertRaises(YouTubePublishError) as ctx:
            validate_youtube_payload({"title": "Test", "privacy_status": "public", "publish_at": future}, now=now)
        self.assertEqual(ctx.exception.error_code, "invalidPublishAt")

        valid = validate_youtube_payload({"title": "Test", "privacy_status": "private", "publish_at": future}, now=now)
        self.assertEqual(valid["status"]["privacyStatus"], "private")
        self.assertEqual(valid["status"]["publishAt"], "2026-12-20T14:00:00Z")

    def test_dry_run_makes_zero_network_calls(self):
        pub = YouTubePublisher(lambda: "", execution_mode="dry_run")
        result = asyncio.run(pub.publish_video(payload={"title": "Safe Dry Run", "privacy_status": "private"}))
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertFalse(result["network_called"])

    def test_idempotency_skips_already_published(self):
        pub = YouTubePublisher(lambda: "tok", execution_mode="live")
        result = asyncio.run(
            pub.publish_video(payload={"title": "Dup"}, existing_external_id="abc12345678", user_confirmed=True)
        )
        self.assertTrue(result["idempotent_skip"])
        self.assertEqual(result["status"], "already_published")

    def test_live_requires_explicit_confirmation(self):
        pub = YouTubePublisher(lambda: "tok", execution_mode="live")
        with self.assertRaises(YouTubePublishError) as ctx:
            asyncio.run(pub.publish_video(payload={"title": "Blocked"}, video_bytes=b"123", user_confirmed=False))
        self.assertEqual(ctx.exception.error_code, "confirmation_required")

    def test_resumable_upload_and_processing_status(self):
        init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example/session"})
        put_resp = MagicMock(status_code=200)
        put_resp.json.return_value = {"id": "vid12345678"}
        proc_resp = MagicMock(status_code=200)
        proc_resp.json.return_value = {
            "items": [{"status": {"uploadStatus": "processed", "privacyStatus": "private"}, "processingDetails": {"processingStatus": "succeeded"}}]
        }
        client = MagicMock()
        client.post = AsyncMock(return_value=init_resp)
        client.put = AsyncMock(return_value=put_resp)
        client.get = AsyncMock(return_value=proc_resp)

        pub = YouTubePublisher(lambda: "tok", execution_mode="live")
        uploaded = asyncio.run(
            pub.publish_video(payload={"title": "Private Upload", "privacy_status": "private"}, video_bytes=b"video-data", user_confirmed=True, client=client)
        )
        self.assertEqual(uploaded["external_id"], "vid12345678")
        proc = asyncio.run(pub.check_processing_status("vid12345678", client=client))
        self.assertEqual(proc["processing_status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
