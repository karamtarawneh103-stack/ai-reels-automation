"""Publish Now with the editor's per-platform copies, YouTube tags and Facebook link."""
from __future__ import annotations

import asyncio
import hashlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_live_publish as base  # noqa: E402  (shared Supabase and vault fakes)

from control_api import main as api_main  # noqa: E402
from control_api.live_publish import LivePublishError, _build_idempotency_key, execute_live_publish_now  # noqa: E402
from control_api.main import app, get_authenticated_context  # noqa: E402

OWNER_ID = base.OWNER_ID
FACEBOOK = {"id": "c1", "external_account_id": "1626432154290530", "access_token_ciphertext": "fbtok"}
INSTAGRAM = {"id": "c2", "external_account_id": "17841403590067206", "access_token_ciphertext": "igtok"}


def _ok(payload):
    response = MagicMock(status_code=200)
    response.json.return_value = payload
    return response


class PerPlatformPublishTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"})
        env.start()
        self.addCleanup(env.stop)

    def _run(self, supabase, http, **overrides):
        kwargs = dict(
            supabase=supabase, owner_user_id=OWNER_ID, platforms=["facebook"], title="", caption="النص المشترك",
            facebook_post_type="text", confirm_live=True, allowed_owner_ids=[OWNER_ID], vault=base._FakeVault(),
            http_client=http,
        )
        kwargs.update(overrides)
        platforms = kwargs.get("platforms") or []
        if "facebook" in platforms and "facebook_page_id" not in kwargs:
            kwargs["facebook_page_id"] = FACEBOOK["external_account_id"]
        if "instagram" in platforms and "instagram_account_id" not in kwargs:
            kwargs["instagram_account_id"] = INSTAGRAM["external_account_id"]
        if not isinstance(getattr(http, "get", None), AsyncMock):
            http.get = AsyncMock(return_value=_ok({"id": FACEBOOK["external_account_id"], "name": "Test Page"}))
        return asyncio.run(execute_live_publish_now(**kwargs))

    def test_each_platform_receives_its_own_text_and_facebook_gets_the_link(self):
        supabase = base._make_fake_supabase({"facebook": FACEBOOK, "instagram": INSTAGRAM},
                                           media={"id": "m1", "storage_path": "o/p.jpg", "mime_type": "image/jpeg"})
        http = MagicMock()
        http.post = AsyncMock(side_effect=[_ok({"id": "fb-1"}), _ok({"id": "container-1"}), _ok({"id": "ig-1"})])
        http.get = AsyncMock(side_effect=[
            _ok({"id": FACEBOOK["external_account_id"], "name": "Test Page"}),
            _ok({"id": INSTAGRAM["external_account_id"], "username": "testig"}),
            _ok({"permalink": "https://www.instagram.com/p/x/"}),
        ])
        result = self._run(
            supabase, http, platforms=["facebook", "instagram"], media_asset_id="m1", instagram_post_type="image",
            platform_texts={"facebook": "نص فيسبوك", "instagram": "نص إنستغرام #وسم"},
            facebook_link_url="https://example.com/story",
        )
        self.assertEqual(result["status"], "published")
        facebook_call, container_call = http.post.await_args_list[0], http.post.await_args_list[1]
        self.assertTrue(facebook_call.args[0].endswith("/1626432154290530/feed"))
        self.assertEqual(facebook_call.kwargs["data"]["message"], "نص فيسبوك")
        self.assertEqual(facebook_call.kwargs["data"]["link"], "https://example.com/story")
        self.assertEqual(container_call.kwargs["data"]["caption"], "نص إنستغرام #وسم")
        self.assertEqual(container_call.kwargs["data"]["image_url"], "https://cdn.example.com/test.mp4?token=abc")

    def test_platform_without_its_own_text_uses_the_shared_caption(self):
        supabase = base._make_fake_supabase({"facebook": FACEBOOK})
        http = MagicMock()
        http.post = AsyncMock(return_value=_ok({"id": "fb-2"}))
        self._run(supabase, http, platform_texts={"instagram": "لا يخص هذا الطلب", "facebook": "   "})
        data = http.post.await_args.kwargs["data"]
        self.assertEqual(data["message"], "النص المشترك")
        self.assertNotIn("link", data)

    def test_a_text_post_may_be_a_link_without_text(self):
        supabase = base._make_fake_supabase({"facebook": FACEBOOK})
        http = MagicMock()
        http.post = AsyncMock(return_value=_ok({"id": "fb-5"}))
        result = self._run(supabase, http, caption="", facebook_link_url="https://example.com/a")
        self.assertEqual(result["status"], "published")
        self.assertEqual(http.post.await_args.kwargs["data"]["link"], "https://example.com/a")

    def test_link_is_sent_only_with_facebook_text_posts(self):
        supabase = base._make_fake_supabase({"facebook": FACEBOOK},
                                           media={"id": "m1", "storage_path": "o/p.jpg", "mime_type": "image/jpeg"})
        http = MagicMock()
        http.post = AsyncMock(return_value=_ok({"id": "fb-3"}))
        self._run(supabase, http, facebook_post_type="photo", media_asset_id="m1", facebook_link_url="https://example.com/a")
        self.assertNotIn("link", http.post.await_args.kwargs["data"])

    def test_invalid_fields_are_rejected_before_anything_is_reserved_or_sent(self):
        cases = [
            (dict(platforms=["instagram"], instagram_post_type="image", media_asset_id="m1",
                  platform_texts={"instagram": "س" * 2201}), "instagram_caption_too_long"),
            (dict(platforms=["youtube"], media_asset_id="m1", platform_texts={"youtube": "و" * 5001}), "youtube_description_too_long"),
            (dict(platforms=["youtube"], media_asset_id="m1", youtube_tags=["ك" * 501]), "youtube_tags_too_long"),
            (dict(facebook_link_url="http://example.com/insecure"), "facebook_link_invalid"),
            (dict(facebook_link_url="https://user:pass@example.com/"), "facebook_link_invalid"),
            (dict(caption="   "), "facebook_text_required"),
        ]
        for overrides, code in cases:
            with self.subTest(code=code, overrides=list(overrides)):
                supabase = MagicMock()
                http = MagicMock()
                http.post = AsyncMock()
                with self.assertRaises(LivePublishError) as raised:
                    self._run(supabase, http, **overrides)
                self.assertEqual(raised.exception.error_code, code)
                supabase.table.assert_not_called()
                supabase.storage.from_.assert_not_called()
                http.post.assert_not_awaited()

    def test_youtube_receives_description_and_tags(self):
        captured = {}

        class Publisher:
            def __init__(self, *_args, **_kwargs):
                pass

            async def publish_video(self, *, payload, **_kwargs):
                captured.update(payload)
                return {"external_id": "yt-1", "url": "https://youtu.be/yt-1", "privacy_status": payload["privacy_status"]}

        supabase = base._make_fake_supabase(
            {"youtube": {"id": "c3", "external_account_id": "UC1", "access_token_ciphertext": "yt",
                         "refresh_token_ciphertext": "r", "token_expires_at": "2099-01-01T00:00:00+00:00"}},
            media={"id": "m1", "storage_path": "o/v.mp4", "mime_type": "video/mp4"},
        )
        with patch("control_api.live_publish.YouTubePublisher", Publisher):
            result = self._run(supabase, MagicMock(), platforms=["youtube"], title="عنوان الفيديو", media_asset_id="m1",
                               platform_texts={"youtube": "وصف خاص بيوتيوب"}, youtube_tags=["تقنية", " ", "تعليم"])
        self.assertEqual(result["status"], "published")
        self.assertEqual(captured["title"], "عنوان الفيديو")
        self.assertEqual(captured["description"], "وصف خاص بيوتيوب")
        self.assertEqual(captured["tags"], ["تقنية", "تعليم"])

    def test_fingerprint_is_unchanged_without_the_new_fields_and_differs_with_them(self):
        common = dict(owner_id=OWNER_ID, platforms=["facebook"], title="t", caption="c", media_asset_id=None,
                      facebook_post_type="text", instagram_post_type="reel", youtube_privacy_status="private")
        legacy = hashlib.sha256("|".join([OWNER_ID, "facebook", "t", "c", "", "text", "reel", "private"]).encode()).hexdigest()
        self.assertEqual(_build_idempotency_key(**common), legacy)
        self.assertNotEqual(_build_idempotency_key(**common, extra='{"texts": {"facebook": "x"}}'), legacy)

    def test_same_key_with_a_different_platform_text_is_a_conflict(self):
        supabase = base._make_fake_supabase({"facebook": FACEBOOK})
        http = MagicMock()
        http.post = AsyncMock(return_value=_ok({"id": "fb-4"}))
        self._run(supabase, http, idempotency_key="key-1", platform_texts={"facebook": "النسخة الأولى"})
        with self.assertRaises(LivePublishError) as raised:
            self._run(supabase, http, idempotency_key="key-1", platform_texts={"facebook": "نسخة مختلفة"})
        self.assertEqual(raised.exception.error_code, "idempotency_key_conflict")
        self.assertEqual(http.post.await_count, 1)


class PublishNowRouteFieldsTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[get_authenticated_context] = lambda: (SimpleNamespace(id=OWNER_ID), MagicMock())
        self.addCleanup(app.dependency_overrides.pop, get_authenticated_context, None)

    def _post(self, body):
        with patch.object(api_main, "execute_live_publish_now", new_callable=AsyncMock, return_value={"status": "published"}) as execute:
            response = TestClient(app).post("/api/v1/studio/publish-now", json=body, headers={"Authorization": "Bearer t"})
        self.assertEqual(response.status_code, 200)
        return execute.await_args.kwargs

    def test_editor_fields_are_forwarded(self):
        kwargs = self._post({
            "platforms": ["youtube", "facebook", "instagram"], "title": "عنوان", "caption": "مشترك", "confirm_live": True,
            "youtube_description": "وصف", "facebook_message": "رسالة", "instagram_caption": "تعليق",
            "youtube_tags": ["a", 5, "b"], "facebook_link_url": "https://example.com/x",
        })
        self.assertEqual(kwargs["platform_texts"], {"youtube": "وصف", "facebook": "رسالة", "instagram": "تعليق"})
        self.assertEqual(kwargs["youtube_tags"], ["a", "b"])
        self.assertEqual(kwargs["facebook_link_url"], "https://example.com/x")

    def test_request_without_the_new_fields_still_works(self):
        kwargs = self._post({"platforms": ["facebook"], "caption": "مشترك", "confirm_live": True,
                             "youtube_tags": "not-a-list", "facebook_link_url": 7, "instagram_caption": "  "})
        self.assertEqual(kwargs["platform_texts"], {})
        self.assertEqual(kwargs["youtube_tags"], [])
        self.assertIsNone(kwargs["facebook_link_url"])


if __name__ == "__main__":
    unittest.main()
