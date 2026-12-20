"""Unit tests for control_api.live_publish."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from control_api.live_publish import (
    LivePublishError,
    execute_live_publish_now,
    verify_owner_authorized,
)


OWNER_ID = "b969d0e5-035d-40db-a38f-3e3dda783936"


class _FakeVault:
    def decrypt(self, value: str) -> str:
        return f"plain-{value}"

    def encrypt(self, value: str) -> str:
        return f"enc-{value}"


def _make_fake_supabase(connections: dict[str, dict], media: dict | None = None) -> MagicMock:
    sb = MagicMock()

    def table_side_effect(name: str):
        tbl = MagicMock()
        filters: dict[str, str] = {}

        def eq(col: str, val: str):
            filters[col] = val
            return tbl

        tbl.select.return_value = tbl
        tbl.eq.side_effect = eq
        tbl.limit.return_value = tbl

        def execute():
            out = MagicMock()
            if name == "platform_connections":
                plat = filters.get("platform", "")
                row = connections.get(plat)
                out.data = [row] if row else []
            elif name == "studio_media_assets":
                out.data = [media] if media else []
            else:
                out.data = []
            return out

        tbl.execute.side_effect = execute
        tbl.update.return_value = tbl
        return tbl

    sb.table.side_effect = table_side_effect

    bucket = MagicMock()
    bucket.create_signed_url.return_value = {"signedURL": "https://cdn.example.com/test.mp4?token=abc"}
    bucket.download.return_value = b"fake-video-bytes"
    sb.storage.from_.return_value = bucket
    return sb


class LivePublishTests(unittest.TestCase):
    def test_verify_owner_rejects_unauthorized(self):
        with self.assertRaises(LivePublishError) as ctx:
            verify_owner_authorized("11111111-1111-1111-1111-111111111111", allowed_owner_ids=[OWNER_ID])
        self.assertEqual(ctx.exception.error_code, "owner_not_allowed")

    def test_requires_explicit_confirm_live(self):
        sb = _make_fake_supabase({})
        with self.assertRaises(LivePublishError) as ctx:
            asyncio.run(
                execute_live_publish_now(
                    supabase=sb,
                    owner_user_id=OWNER_ID,
                    platforms=["facebook"],
                    title="Test",
                    caption="Hello",
                    confirm_live=False,
                    allowed_owner_ids=[OWNER_ID],
                    vault=_FakeVault(),
                )
            )
        self.assertEqual(ctx.exception.error_code, "confirmation_required")

    def test_facebook_video_publish_success(self):
        sb = _make_fake_supabase(
            {"facebook": {"id": "c1", "external_account_id": "1626432154290530", "access_token_ciphertext": "fbtok"}},
            media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
        )
        post_resp = MagicMock(status_code=200)
        post_resp.json.return_value = {"id": "999888777"}
        http = MagicMock()
        http.post = AsyncMock(return_value=post_resp)

        res = asyncio.run(
            execute_live_publish_now(
                supabase=sb,
                owner_user_id=OWNER_ID,
                platforms=["facebook"],
                title="HT Studio",
                caption="إعلان تجريبي",
                media_asset_id="m1",
                facebook_post_type="video",
                confirm_live=True,
                allowed_owner_ids=[OWNER_ID],
                vault=_FakeVault(),
                http_client=http,
            )
        )
        self.assertEqual(res["status"], "published")
        self.assertEqual(res["published_count"], 1)
        self.assertEqual(res["results"][0]["external_id"], "999888777")

    def test_instagram_reel_two_step_publish_success(self):
        sb = _make_fake_supabase(
            {"instagram": {"id": "c2", "external_account_id": "17841403590067206", "access_token_ciphertext": "igtok"}},
            media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
        )
        create_resp = MagicMock(status_code=200)
        create_resp.json.return_value = {"id": "container_1"}
        status_resp = MagicMock(status_code=200)
        status_resp.json.return_value = {"status_code": "FINISHED"}
        pub_resp = MagicMock(status_code=200)
        pub_resp.json.return_value = {"id": "ig_media_1"}
        meta_resp = MagicMock(status_code=200)
        meta_resp.json.return_value = {"permalink": "https://www.instagram.com/reel/abc/"}

        http = MagicMock()
        http.post = AsyncMock(side_effect=[create_resp, pub_resp])
        http.get = AsyncMock(side_effect=[status_resp, meta_resp])

        res = asyncio.run(
            execute_live_publish_now(
                supabase=sb,
                owner_user_id=OWNER_ID,
                platforms=["instagram"],
                title="HT Studio",
                caption="إعلان تجريبي",
                media_asset_id="m1",
                instagram_post_type="reel",
                confirm_live=True,
                allowed_owner_ids=[OWNER_ID],
                vault=_FakeVault(),
                http_client=http,
            )
        )
        self.assertEqual(res["status"], "published")
        self.assertEqual(res["results"][0]["url"], "https://www.instagram.com/reel/abc/")

    def test_youtube_private_upload_success(self):
        sb = _make_fake_supabase(
            {
                "youtube": {
                    "id": "c3",
                    "external_account_id": "UCGl1AOeHgAm4SS7VhedCglw",
                    "access_token_ciphertext": "yttok",
                    "refresh_token_ciphertext": "ytrtok",
                    "token_expires_at": "2099-01-01T00:00:00+00:00",
                }
            },
            media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
        )
        init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example/session"})
        put_resp = MagicMock(status_code=200)
        put_resp.json.return_value = {"id": "yt_vid_123"}
        http = MagicMock()
        http.post = AsyncMock(return_value=init_resp)
        http.put = AsyncMock(return_value=put_resp)

        res = asyncio.run(
            execute_live_publish_now(
                supabase=sb,
                owner_user_id=OWNER_ID,
                platforms=["youtube"],
                title="منصة HT Studio — إطلاق تجريبي",
                caption="إعلان تجريبي",
                media_asset_id="m1",
                youtube_privacy_status="private",
                confirm_live=True,
                allowed_owner_ids=[OWNER_ID],
                vault=_FakeVault(),
                http_client=http,
            )
        )
        self.assertEqual(res["status"], "published")
        self.assertEqual(res["results"][0]["external_id"], "yt_vid_123")
        self.assertEqual(res["results"][0]["privacy_status"], "private")


if __name__ == "__main__":
    unittest.main()
