"""Unit tests for control_api.live_publish."""
from __future__ import annotations

import asyncio
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from control_api.live_publish import (
    LivePublishError,
    execute_live_publish_now,
    verify_owner_authorized,
    _publish_instagram_live,
    _validate_instagram_reel_media,
)


OWNER_ID = "b969d0e5-035d-40db-a38f-3e3dda783936"

# Publish Now resolves the Graph API version from the environment only and fails
# closed without it, so the whole module runs with an explicit configured version.
_GRAPH_VERSION_ENV = patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"})


def setUpModule() -> None:
    _GRAPH_VERSION_ENV.start()


def tearDownModule() -> None:
    _GRAPH_VERSION_ENV.stop()


class _FakeVault:
    def decrypt(self, value: str) -> str:
        return f"plain-{value}"

    def encrypt(self, value: str) -> str:
        return f"enc-{value}"


def _make_fake_supabase(connections: dict[str, dict], media: dict | None = None) -> MagicMock:
    sb = MagicMock()

    idempotency_rows: dict[tuple[str, str], dict] = {}

    def table_side_effect(name: str):
        tbl = MagicMock()
        if name == "studio_publish_idempotency":
            filters: dict[str, str] = {}
            operation = {"kind": "select", "values": {}}
            def eq(col: str, val: str):
                filters[col] = val
                return tbl
            def insert(values):
                operation["kind"] = "insert"
                operation["values"] = values
                return tbl
            def update(values):
                operation["kind"] = "update"
                operation["values"] = values
                return tbl
            def execute():
                key = (operation["values"].get("owner_user_id", filters.get("owner_user_id")),
                       operation["values"].get("idempotency_key", filters.get("idempotency_key")))
                if operation["kind"] == "insert":
                    if key in idempotency_rows:
                        raise RuntimeError("duplicate key")
                    idempotency_rows[key] = dict(operation["values"])
                    return SimpleNamespace(data=[dict(idempotency_rows[key])])
                if operation["kind"] == "update":
                    current = idempotency_rows.get(key)
                    if current and all(current.get(k) == v for k, v in filters.items()):
                        current.update(operation["values"])
                        return SimpleNamespace(data=[dict(current)])
                    return SimpleNamespace(data=[])
                current = idempotency_rows.get(key)
                return SimpleNamespace(data=[dict(current)] if current else [])
            tbl.eq.side_effect = eq
            tbl.insert.side_effect = insert
            tbl.update.side_effect = update
            tbl.select.return_value = tbl
            tbl.limit.return_value = tbl
            tbl.execute.side_effect = execute
            return tbl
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
                entry = connections.get(plat)
                rows = list(entry) if isinstance(entry, list) else ([entry] if entry else [])
                expected_account_id = filters.get("external_account_id")
                if expected_account_id is not None:
                    rows = [r for r in rows if r.get("external_account_id") == expected_account_id]
                out.data = rows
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

        with patch("control_api.live_publish._probe_instagram_reel_metadata", return_value={
            "width": 1080, "height": 1920, "duration_sec": 30,
        }):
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


    def test_invalid_reel_aspect_ratio_is_rejected_before_meta_request(self):
        sb = _make_fake_supabase(
            {"instagram": {"id": "c2", "external_account_id": "17841403590067206", "access_token_ciphertext": "igtok"}},
            media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
        )
        http = MagicMock()
        http.post = AsyncMock()
        with patch("control_api.live_publish._probe_instagram_reel_metadata", return_value={
            "width": 1920, "height": 1080, "duration_sec": 30,
        }):
            with self.assertRaises(LivePublishError) as ctx:
                asyncio.run(execute_live_publish_now(
                    supabase=sb, owner_user_id=OWNER_ID, platforms=["instagram"],
                    title="Test", caption="Test", media_asset_id="m1",
                    instagram_post_type="reel", confirm_live=True,
                    allowed_owner_ids=[OWNER_ID], vault=_FakeVault(), http_client=http,
                ))
        self.assertEqual(ctx.exception.error_code, "instagram_reel_aspect_ratio_invalid")
        http.post.assert_not_awaited()

    def test_invalid_reel_duration_is_rejected_before_meta_request(self):
        sb = _make_fake_supabase(
            {"instagram": {"id": "c2", "external_account_id": "17841403590067206", "access_token_ciphertext": "igtok"}},
            media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
        )
        http = MagicMock()
        http.post = AsyncMock()
        with patch("control_api.live_publish._probe_instagram_reel_metadata", return_value={
            "width": 1080, "height": 1920, "duration_sec": 95,
        }):
            with self.assertRaises(LivePublishError) as ctx:
                asyncio.run(execute_live_publish_now(
                    supabase=sb, owner_user_id=OWNER_ID, platforms=["instagram"],
                    title="Test", caption="Test", media_asset_id="m1",
                    instagram_post_type="reel", confirm_live=True,
                    allowed_owner_ids=[OWNER_ID], vault=_FakeVault(), http_client=http,
                ))
        self.assertEqual(ctx.exception.error_code, "instagram_reel_duration_invalid")
        http.post.assert_not_awaited()

    def test_live_publish_rejects_unapproved_instagram_account(self):
        sb = _make_fake_supabase({
            "instagram": {
                "id": "c-unapproved",
                "external_account_id": "17841400000000000",
                "access_token_ciphertext": "igtok",
            }
        })
        http = MagicMock()
        http.post = AsyncMock()
        result = asyncio.run(execute_live_publish_now(
            supabase=sb,
            owner_user_id=OWNER_ID,
            platforms=["instagram"],
            title="Test",
            caption="Test",
            instagram_post_type="image",
            confirm_live=True,
            allowed_owner_ids=[OWNER_ID],
            vault=_FakeVault(),
            http_client=http,
        ))
        self.assertEqual(result["results"][0]["error_code"], "account_not_connected")
        http.post.assert_not_awaited()

    def test_youtube_private_upload_success(self):
        sb = _make_fake_supabase(
            {
                "youtube": {
                    "id": "c3",
                    "external_account_id": "UCGl1AOeHgAm4SS7VhedCglw",
                    "account_name": "HT STUDIO DESIGN",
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
                youtube_channel_id="UCGl1AOeHgAm4SS7VhedCglw",
                confirm_live=True,
                allowed_owner_ids=[OWNER_ID],
                vault=_FakeVault(),
                http_client=http,
            )
        )
        self.assertEqual(res["status"], "published")
        self.assertEqual(res["results"][0]["external_id"], "yt_vid_123")
        self.assertEqual(res["results"][0]["privacy_status"], "private")

    def test_youtube_multi_channel_publishes_to_each_selected_channel(self):
        channels = [
            {
                "id": "c-yt-1",
                "external_account_id": "UC_HT_STUDIO_1",
                "account_name": "HT STUDIO DESIGN",
                "access_token_ciphertext": "tok-ch1",
                "refresh_token_ciphertext": "rtok-ch1",
                "token_expires_at": "2099-01-01T00:00:00+00:00",
            },
            {
                "id": "c-yt-2",
                "external_account_id": "UC_HT_LAB_2",
                "account_name": "HT Studio Lab",
                "access_token_ciphertext": "tok-ch2",
                "refresh_token_ciphertext": "rtok-ch2",
                "token_expires_at": "2099-01-01T00:00:00+00:00",
            },
        ]
        sb = _make_fake_supabase(
            {"youtube": channels},
            media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
        )
        for channel_id, expected_token, video_id in (
            ("UC_HT_STUDIO_1", "Bearer plain-tok-ch1", "vid_ch1"),
            ("UC_HT_LAB_2", "Bearer plain-tok-ch2", "vid_ch2"),
        ):
            with self.subTest(channel_id=channel_id):
                init_resp = MagicMock(status_code=200, headers={"Location": f"https://upload.example/{channel_id}"})
                put_resp = MagicMock(status_code=200)
                put_resp.json.return_value = {"id": video_id}
                http = MagicMock()
                http.post = AsyncMock(return_value=init_resp)
                http.put = AsyncMock(return_value=put_resp)
                res = asyncio.run(
                    execute_live_publish_now(
                        supabase=sb,
                        owner_user_id=OWNER_ID,
                        platforms=["youtube"],
                        title="فيديو تجريبي متعدد القنوات",
                        caption="وصف تجريبي",
                        media_asset_id="m1",
                        youtube_privacy_status="private",
                        youtube_channel_id=channel_id,
                        confirm_live=True,
                        allowed_owner_ids=[OWNER_ID],
                        vault=_FakeVault(),
                        http_client=http,
                    )
                )
                self.assertEqual(res["status"], "published")
                self.assertFalse(res["duplicate_prevented"])
                self.assertEqual(res["results"][0]["external_id"], video_id)
                self.assertEqual(http.post.await_args.kwargs["headers"]["Authorization"], expected_token)

    def test_youtube_blocks_unselected_or_mismatched_channel(self):
        sb = _make_fake_supabase(
            {
                "youtube": [
                    {
                        "id": "c-wrong",
                        "external_account_id": "UC_WRONG_CHANNEL",
                        "account_name": "D.r Assefa Tarawneh 3",
                        "access_token_ciphertext": "tok-wrong",
                        "refresh_token_ciphertext": "rtok-wrong",
                        "token_expires_at": "2099-01-01T00:00:00+00:00",
                    }
                ]
            },
            media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
        )
        http = MagicMock()
        http.post = AsyncMock()
        res = asyncio.run(
            execute_live_publish_now(
                supabase=sb,
                owner_user_id=OWNER_ID,
                platforms=["youtube"],
                title="تجربة رفض قناة غير مختارة",
                caption="وصف",
                media_asset_id="m1",
                youtube_privacy_status="private",
                youtube_channel_id="UC_HT_STUDIO_1",
                confirm_live=True,
                allowed_owner_ids=[OWNER_ID],
                vault=_FakeVault(),
                http_client=http,
            )
        )
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["results"][0]["error_code"], "youtube_channel_mismatch")
        http.post.assert_not_awaited()

    def test_youtube_blocks_missing_channel_selection_fail_closed(self):
        for missing_id in (None, "", "   "):
            with self.subTest(youtube_channel_id=missing_id):
                sb = _make_fake_supabase(
                    {
                        "youtube": [
                            {
                                "id": "c-yt-1",
                                "external_account_id": "UC_HT_STUDIO_1",
                                "account_name": "HT STUDIO DESIGN",
                                "access_token_ciphertext": "tok-ch1",
                                "refresh_token_ciphertext": "rtok-ch1",
                                "token_expires_at": "2099-01-01T00:00:00+00:00",
                            }
                        ]
                    },
                    media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
                )
                http = MagicMock()
                http.post = AsyncMock()
                res = asyncio.run(
                    execute_live_publish_now(
                        supabase=sb,
                        owner_user_id=OWNER_ID,
                        platforms=["youtube"],
                        title="تجربة غياب معرّف القناة",
                        caption="وصف",
                        media_asset_id="m1",
                        youtube_privacy_status="private",
                        youtube_channel_id=missing_id,
                        confirm_live=True,
                        allowed_owner_ids=[OWNER_ID],
                        vault=_FakeVault(),
                        http_client=http,
                    )
                )
                self.assertEqual(res["status"], "failed")
                self.assertEqual(res["results"][0]["error_code"], "youtube_channel_id_required")
                http.post.assert_not_awaited()

    def test_youtube_upload_sends_explicit_privacy_status_defaulting_to_private(self):
        for requested_privacy, expected_privacy in ((None, "private"), ("unlisted", "unlisted")):
            with self.subTest(requested_privacy=requested_privacy):
                sb = _make_fake_supabase(
                    {
                        "youtube": [
                            {
                                "id": "c-yt-1",
                                "external_account_id": "UC_HT_STUDIO_1",
                                "account_name": "",
                                "access_token_ciphertext": "tok-ch1",
                                "refresh_token_ciphertext": "rtok-ch1",
                                "token_expires_at": "2099-01-01T00:00:00+00:00",
                            }
                        ]
                    },
                    media={"id": "m1", "storage_path": "owner/test.mp4", "mime_type": "video/mp4"},
                )
                init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example/privacy"})
                put_resp = MagicMock(status_code=200)
                put_resp.json.return_value = {"id": f"yt-priv-{expected_privacy}"}
                http = MagicMock()
                http.post = AsyncMock(return_value=init_resp)
                http.put = AsyncMock(return_value=put_resp)
                kwargs = dict(
                    supabase=sb,
                    owner_user_id=OWNER_ID,
                    platforms=["youtube"],
                    title="تجربة خصوصية الرفع",
                    caption="وصف تجريبي",
                    media_asset_id="m1",
                    youtube_channel_id="UC_HT_STUDIO_1",
                    confirm_live=True,
                    allowed_owner_ids=[OWNER_ID],
                    vault=_FakeVault(),
                    http_client=http,
                )
                if requested_privacy is not None:
                    kwargs["youtube_privacy_status"] = requested_privacy
                res = asyncio.run(execute_live_publish_now(**kwargs))
                self.assertEqual(res["status"], "published")
                sent_body = http.post.await_args.kwargs["json"]
                self.assertEqual(sent_body["status"]["privacyStatus"], expected_privacy)
                self.assertEqual(res["results"][0]["privacy_status"], expected_privacy)


    def test_publish_now_duplicate_is_blocked_after_process_cache_loss(self):
        sb = _make_fake_supabase({
            "facebook": {
                "id": "c1",
                "external_account_id": "1626432154290530",
                "access_token_ciphertext": "fbtok",
            }
        })
        first_response = MagicMock(status_code=200)
        first_response.json.return_value = {"id": "durable-post-1"}
        first_http = MagicMock()
        first_http.post = AsyncMock(return_value=first_response)
        kwargs = dict(
            supabase=sb,
            owner_user_id=OWNER_ID,
            platforms=["facebook"],
            title="Durable idempotency",
            caption="same request after restart",
            facebook_post_type="text",
            confirm_live=True,
            allowed_owner_ids=[OWNER_ID],
            vault=_FakeVault(),
        )
        first = asyncio.run(execute_live_publish_now(http_client=first_http, **kwargs))
        self.assertEqual(first["status"], "published")
        self.assertEqual(first_http.post.await_count, 1)

        # A second call uses the same persistent Supabase ledger but a fresh HTTP
        # client and a fresh invocation, simulating process memory loss/restart.
        second_http = MagicMock()
        second_http.post = AsyncMock()
        second = asyncio.run(execute_live_publish_now(http_client=second_http, **kwargs))
        self.assertTrue(second["duplicate_prevented"])
        self.assertEqual(second["results"][0]["external_id"], "durable-post-1")
        second_http.post.assert_not_awaited()



class InstagramContainerReadinessTests(unittest.TestCase):
    @staticmethod
    def response(payload, status_code=200):
        value = MagicMock(status_code=status_code)
        value.json.return_value = payload
        return value

    def call_publish(self, http, post_type="reel", **kwargs):
        return asyncio.run(_publish_instagram_live(
            account={"external_account_id": "17841403590067206"},
            access_token="test-token",
            post_type=post_type,
            caption="test caption",
            media_url="https://cdn.example.test/media.mp4",
            http=http,
            **kwargs,
        ))

    def test_reel_publishes_only_after_finished(self):
        create = self.response({"id": "container-ready"})
        finished = self.response({"status_code": "FINISHED"})
        published = self.response({"id": "media-ready"})
        permalink = self.response({"permalink": "https://www.instagram.com/reel/test/"})
        http = MagicMock()
        http.post = AsyncMock(side_effect=[create, published])
        http.get = AsyncMock(side_effect=[finished, permalink])

        result = self.call_publish(http)

        self.assertEqual(result["status"], "published")
        self.assertEqual(http.post.await_count, 2)
        self.assertIn("/media_publish", http.post.await_args_list[1].args[0])

    def test_reel_timeout_never_calls_media_publish(self):
        create = self.response({"id": "container-pending"})
        pending = self.response({"status_code": "IN_PROGRESS"})
        http = MagicMock()
        http.post = AsyncMock(return_value=create)
        http.get = AsyncMock(return_value=pending)

        result = self.call_publish(http, max_poll_attempts=2, poll_interval_seconds=0)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "instagram_container_timeout")
        self.assertIn("9:16", result["detail"])
        self.assertEqual(http.post.await_count, 1)
        self.assertNotIn("/media_publish", http.post.await_args.args[0])

    def test_error_and_expired_never_call_media_publish(self):
        for state in ("ERROR", "EXPIRED"):
            with self.subTest(state=state):
                create = self.response({"id": "container-" + state.lower()})
                status = self.response({"status_code": state})
                http = MagicMock()
                http.post = AsyncMock(return_value=create)
                http.get = AsyncMock(return_value=status)

                result = self.call_publish(http, max_poll_attempts=2, poll_interval_seconds=0)

                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error_code"], "instagram_container_" + state.lower())
                self.assertEqual(http.post.await_count, 1)
                self.assertNotIn("/media_publish", http.post.await_args.args[0])

    def test_image_publishes_without_status_polling(self):
        create = self.response({"id": "image-container"})
        published = self.response({"id": "image-media"})
        permalink = self.response({"permalink": "https://www.instagram.com/p/test/"})
        http = MagicMock()
        http.post = AsyncMock(side_effect=[create, published])
        http.get = AsyncMock(return_value=permalink)

        result = self.call_publish(http, post_type="image")

        self.assertEqual(result["status"], "published")
        self.assertEqual(http.get.await_count, 1)  # permalink lookup only; no container status poll
        self.assertIn("image-media", http.get.await_args.args[0])
        self.assertEqual(http.post.await_count, 2)

    def test_reel_poll_defaults_are_120_seconds(self):
        import inspect
        parameters = inspect.signature(_publish_instagram_live).parameters
        self.assertEqual(parameters["max_poll_attempts"].default, 24)
        self.assertEqual(parameters["poll_interval_seconds"].default, 5.0)


if __name__ == "__main__":
    unittest.main()


class StrictLiveConfirmationRouteTests(unittest.TestCase):
    def test_string_false_does_not_enable_live_publish(self):
        from control_api import main as api_main

        fake_user = SimpleNamespace(id=OWNER_ID)
        fake_supabase = MagicMock()
        with patch.object(
            api_main,
            "execute_live_publish_now",
            new=AsyncMock(return_value={"status": "dry_run"}),
        ) as execute:
            result = asyncio.run(
                api_main.studio_publish_now(
                    {"confirm_live": "false"},
                    context=(fake_user, fake_supabase),
                )
            )

        self.assertEqual(result["status"], "dry_run")
        self.assertIs(execute.await_args.kwargs["confirm_live"], False)

    def test_boolean_true_remains_an_explicit_confirmation(self):
        from control_api import main as api_main

        fake_user = SimpleNamespace(id=OWNER_ID)
        fake_supabase = MagicMock()
        with patch.object(
            api_main,
            "execute_live_publish_now",
            new=AsyncMock(return_value={"status": "dry_run"}),
        ) as execute:
            asyncio.run(
                api_main.studio_publish_now(
                    {"confirm_live": True},
                    context=(fake_user, fake_supabase),
                )
            )

        self.assertIs(execute.await_args.kwargs["confirm_live"], True)


def _mp4_box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


def _synthetic_mp4(width: int, height: int, duration_seconds: int, *, rotation: int = 0, brand: bytes = b"isom") -> bytes:
    ftyp = _mp4_box(b"ftyp", brand + b"\x00\x00\x00\x00" + brand)
    mvhd = bytearray(100)
    mvhd[0] = 0
    mvhd[12:16] = struct.pack(">I", 1000)
    mvhd[16:20] = struct.pack(">I", duration_seconds * 1000)
    mvhd_box = _mp4_box(b"mvhd", bytes(mvhd))

    tkhd = bytearray(84)
    tkhd[0] = 0
    matrix_offset = 40
    matrices = {
        0: (65536, 0, 0, 0, 65536, 0, 0, 0, 1073741824),
        90: (0, 65536, 0, -65536, 0, 0, 0, 0, 1073741824),
        180: (-65536, 0, 0, 0, -65536, 0, 0, 0, 1073741824),
        270: (0, -65536, 0, 65536, 0, 0, 0, 0, 1073741824),
    }
    for index, value in enumerate(matrices[rotation]):
        tkhd[matrix_offset + index * 4:matrix_offset + (index + 1) * 4] = struct.pack(">i", value)
    tkhd[76:80] = struct.pack(">I", width << 16)
    tkhd[80:84] = struct.pack(">I", height << 16)
    tkhd_box = _mp4_box(b"tkhd", bytes(tkhd))

    hdlr = bytearray(24)
    hdlr[8:12] = b"vide"
    hdlr_box = _mp4_box(b"hdlr", bytes(hdlr))
    mdia = _mp4_box(b"mdia", hdlr_box)
    trak = _mp4_box(b"trak", tkhd_box + mdia)
    moov = _mp4_box(b"moov", mvhd_box + trak)
    return ftyp + moov


class InstagramReelStdlibFallbackTests(unittest.TestCase):
    def _validate_without_ffprobe(self, video: bytes) -> None:
        with patch("control_api.live_publish.shutil.which", return_value=None):
            _validate_instagram_reel_media(video)

    def test_valid_mp4_and_mov_are_accepted_without_ffprobe(self):
        for brand in (b"isom", b"qt  "):
            with self.subTest(brand=brand):
                self._validate_without_ffprobe(
                    _synthetic_mp4(1080, 1920, 30, rotation=0, brand=brand)
                )

    def test_rotation_matrix_swaps_display_dimensions(self):
        # Stored landscape track becomes portrait after a 90-degree tkhd rotation.
        self._validate_without_ffprobe(_synthetic_mp4(1920, 1080, 30, rotation=90))

    def test_16_by_9_video_is_rejected_without_ffprobe(self):
        with self.assertRaises(LivePublishError) as ctx:
            self._validate_without_ffprobe(_synthetic_mp4(1920, 1080, 30))
        self.assertEqual(ctx.exception.error_code, "instagram_reel_aspect_ratio_invalid")

    def test_duration_outside_range_is_rejected_without_ffprobe(self):
        for duration in (2, 91):
            with self.subTest(duration=duration):
                with self.assertRaises(LivePublishError) as ctx:
                    self._validate_without_ffprobe(_synthetic_mp4(1080, 1920, duration))
                self.assertEqual(ctx.exception.error_code, "instagram_reel_duration_invalid")

    def test_corrupt_or_truncated_header_is_rejected_without_ffprobe(self):
        for video in (b"", b"\x00\x00\x00\x20ftyp", b"\x00\x00\x00\x08moov"):
            with self.subTest(video=video):
                with self.assertRaises(LivePublishError) as ctx:
                    self._validate_without_ffprobe(video)
                self.assertEqual(ctx.exception.error_code, "instagram_media_invalid")
