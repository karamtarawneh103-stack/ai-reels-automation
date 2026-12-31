from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from control_api.live_publish import LivePublishError, execute_live_publish_now
from control_api.preflight import build_platform_capabilities
from control_api.studio_fingerprint import canonical_payload_fingerprint
from workers.meta_credentials import MetaCredential, MetaCredentialError, load_meta_credentials
from workers.publishers.common import PublisherError
from workers.publishers.facebook_publisher import FacebookPublisher
from workers.publishers.instagram_publisher import InstagramPublisher

OWNER_ID = "11111111-1111-4111-8111-111111111111"
FB_SCOPES = frozenset({
    "pages_manage_posts",
    "pages_manage_engagement",
    "pages_read_engagement",
    "pages_show_list",
})
IG_SCOPES = frozenset({"instagram_basic", "instagram_content_publish"})


class _FakeVault:
    def decrypt(self, ciphertext: str) -> str:
        return f"decrypted:{ciphertext}"


def _ok(payload: dict) -> MagicMock:
    resp = MagicMock(status_code=200)
    resp.json.return_value = payload
    return resp


def _make_multi_account_supabase(connection_rows: list[dict], media: dict | None = None):
    idem_store: dict[tuple[str, str], dict] = {}

    class _Query:
        def __init__(self, table: str):
            self._table = table
            self._filters: dict[str, object] = {}
            self._mode = "select"
            self._payload = None

        def select(self, *_args):
            return self

        def eq(self, key: str, value: object):
            self._filters[key] = value
            return self

        def limit(self, _n: int):
            return self

        def insert(self, row: dict):
            self._mode = "insert"
            self._payload = dict(row)
            return self

        def update(self, patch_data: dict):
            self._mode = "update"
            self._payload = dict(patch_data)
            return self

        def execute(self):
            if self._table == "platform_connections":
                matched = []
                for row in connection_rows:
                    if all(row.get(k) == v for k, v in self._filters.items()):
                        matched.append(dict(row))
                return SimpleNamespace(data=matched)
            if self._table == "studio_media_assets":
                if media and self._filters.get("id") == media.get("id"):
                    return SimpleNamespace(data=[dict(media)])
                return SimpleNamespace(data=[])
            if self._table == "studio_publish_idempotency":
                owner = str(self._filters.get("owner_user_id") or (self._payload or {}).get("owner_user_id") or "")
                key = str(self._filters.get("idempotency_key") or (self._payload or {}).get("idempotency_key") or "")
                if self._mode == "insert":
                    if (owner, key) in idem_store:
                        raise RuntimeError("duplicate")
                    idem_store[(owner, key)] = dict(self._payload)
                    return SimpleNamespace(data=[{"idempotency_key": key}])
                if self._mode == "update":
                    existing = idem_store.get((owner, key))
                    if existing and existing.get("status") == self._filters.get("status"):
                        existing.update(self._payload)
                        return SimpleNamespace(data=[{"idempotency_key": key}])
                    return SimpleNamespace(data=[])
                existing = idem_store.get((owner, key))
                return SimpleNamespace(data=[dict(existing)] if existing else [])
            return SimpleNamespace(data=[])

    sb = MagicMock()
    sb.table.side_effect = lambda name: _Query(name)
    storage_bucket = MagicMock()
    storage_bucket.create_signed_url.return_value = {"signedURL": "https://cdn.example.com/asset.jpg"}
    storage_bucket.download.return_value = b"fake-bytes"
    sb.storage.from_.return_value = storage_bucket
    return sb


class _LiveFakeGraphClient:
    mock_only = False

    def __init__(self, responses: list[dict]):
        self._responses = list(responses)
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method: str, path: str, params: dict) -> dict:
        self.calls.append((method, path, dict(params)))
        if not self._responses:
            raise AssertionError(f"Unexpected Graph API call: {method} {path}")
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class MetaDynamicAccountGuardTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"})
        env.start()
        self.addCleanup(env.stop)

    def test_switching_facebook_pages_dynamically_without_code_changes(self):
        sb = _make_multi_account_supabase([
            {
                "id": "fb-conn-a",
                "owner_user_id": OWNER_ID,
                "platform": "facebook",
                "external_account_id": "page-alpha-100",
                "account_name": "Alpha Page",
                "connection_status": "connected",
                "access_token_ciphertext": "tok-alpha",
            },
            {
                "id": "fb-conn-b",
                "owner_user_id": OWNER_ID,
                "platform": "facebook",
                "external_account_id": "page-beta-200",
                "account_name": "Beta Page",
                "connection_status": "connected",
                "access_token_ciphertext": "tok-beta",
            },
        ])
        for page_id, expected_post in (("page-alpha-100", "post-a"), ("page-beta-200", "post-b")):
            with self.subTest(page_id=page_id):
                http = MagicMock()
                http.get = AsyncMock(return_value=_ok({"id": page_id, "name": f"Page {page_id}"}))
                http.post = AsyncMock(return_value=_ok({"id": expected_post}))
                res = asyncio.run(
                    execute_live_publish_now(
                        supabase=sb,
                        owner_user_id=OWNER_ID,
                        platforms=["facebook"],
                        title="Switch test",
                        caption="منشور تجريبي",
                        facebook_post_type="text",
                        facebook_page_id=page_id,
                        confirm_live=True,
                        allowed_owner_ids=[OWNER_ID],
                        vault=_FakeVault(),
                        http_client=http,
                    )
                )
                self.assertEqual(res["status"], "published")
                self.assertEqual(res["results"][0]["external_id"], expected_post)
                self.assertTrue(http.post.await_args.args[0].endswith(f"/{page_id}/feed"))

    def test_switching_instagram_accounts_dynamically_without_code_changes(self):
        sb = _make_multi_account_supabase(
            [
                {
                    "id": "ig-conn-a",
                    "owner_user_id": OWNER_ID,
                    "platform": "instagram",
                    "external_account_id": "ig-alpha-100",
                    "account_name": "alpha_ig",
                    "connection_status": "connected",
                    "access_token_ciphertext": "tok-ig-a",
                },
                {
                    "id": "ig-conn-b",
                    "owner_user_id": OWNER_ID,
                    "platform": "instagram",
                    "external_account_id": "ig-beta-200",
                    "account_name": "beta_ig",
                    "connection_status": "connected",
                    "access_token_ciphertext": "tok-ig-b",
                },
            ],
            media={"id": "m1", "storage_path": "owner/pic.jpg", "mime_type": "image/jpeg"},
        )
        for ig_id in ("ig-alpha-100", "ig-beta-200"):
            with self.subTest(ig_id=ig_id):
                http = MagicMock()
                http.get = AsyncMock(side_effect=[
                    _ok({"id": ig_id, "username": f"user_{ig_id}"}),
                    _ok({"permalink": f"https://www.instagram.com/p/{ig_id}/"}),
                ])
                http.post = AsyncMock(side_effect=[_ok({"id": "cont-1"}), _ok({"id": "media-1"})])
                res = asyncio.run(
                    execute_live_publish_now(
                        supabase=sb,
                        owner_user_id=OWNER_ID,
                        platforms=["instagram"],
                        title="Switch IG",
                        caption="صورة تجريبية",
                        media_asset_id="m1",
                        instagram_post_type="image",
                        instagram_account_id=ig_id,
                        confirm_live=True,
                        allowed_owner_ids=[OWNER_ID],
                        vault=_FakeVault(),
                        http_client=http,
                    )
                )
                self.assertEqual(res["status"], "published")
                self.assertTrue(http.post.await_args_list[0].args[0].endswith(f"/{ig_id}/media"))
                self.assertTrue(http.post.await_args_list[1].args[0].endswith(f"/{ig_id}/media_publish"))

    def test_missing_meta_account_ids_fail_closed_before_db_or_network(self):
        for platform, expected_code in (
            ("facebook", "facebook_page_id_required"),
            ("instagram", "instagram_account_id_required"),
        ):
            with self.subTest(platform=platform):
                sb = MagicMock()
                http = MagicMock()
                http.post = AsyncMock()
                http.get = AsyncMock()
                with self.assertRaises(LivePublishError) as ctx:
                    asyncio.run(
                        execute_live_publish_now(
                            supabase=sb,
                            owner_user_id=OWNER_ID,
                            platforms=[platform],
                            title="Missing ID",
                            caption="اختبار",
                            facebook_post_type="text",
                            instagram_post_type="image",
                            confirm_live=True,
                            allowed_owner_ids=[OWNER_ID],
                            vault=_FakeVault(),
                            http_client=http,
                        )
                    )
                self.assertEqual(ctx.exception.error_code, expected_code)
                self.assertEqual(ctx.exception.status_code, 400)
                sb.table.assert_not_called()
                http.get.assert_not_awaited()
                http.post.assert_not_awaited()

    def test_unauthorized_facebook_page_rejected_fail_closed(self):
        sb = _make_multi_account_supabase([
            {
                "id": "fb-owned",
                "owner_user_id": OWNER_ID,
                "platform": "facebook",
                "external_account_id": "page-owned-1",
                "account_name": "Owned Page",
                "connection_status": "connected",
                "access_token_ciphertext": "tok",
            }
        ])
        http = MagicMock()
        http.get = AsyncMock()
        http.post = AsyncMock()
        res = asyncio.run(
            execute_live_publish_now(
                supabase=sb,
                owner_user_id=OWNER_ID,
                platforms=["facebook"],
                title="Unauthorized",
                caption="محاولة غير مصرح بها",
                facebook_post_type="text",
                facebook_page_id="page-unauthorized-999",
                confirm_live=True,
                allowed_owner_ids=[OWNER_ID],
                vault=_FakeVault(),
                http_client=http,
            )
        )
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["results"][0]["error_code"], "facebook_page_mismatch")
        http.get.assert_not_awaited()
        http.post.assert_not_awaited()

    def test_facebook_token_identity_mismatch_blocks_publish(self):
        sb = _make_multi_account_supabase([
            {
                "id": "fb-owned",
                "owner_user_id": OWNER_ID,
                "platform": "facebook",
                "external_account_id": "page-owned-1",
                "account_name": "Owned Page",
                "connection_status": "connected",
                "access_token_ciphertext": "wrong-page-token",
            }
        ])
        http = MagicMock()
        # Meta Graph API returns a different page ID than selected
        http.get = AsyncMock(return_value=_ok({"id": "page-other-999", "name": "Other Page"}))
        http.post = AsyncMock()
        res = asyncio.run(
            execute_live_publish_now(
                supabase=sb,
                owner_user_id=OWNER_ID,
                platforms=["facebook"],
                title="Token mismatch",
                caption="اختبار عدم تطابق التوكن",
                facebook_post_type="text",
                facebook_page_id="page-owned-1",
                confirm_live=True,
                allowed_owner_ids=[OWNER_ID],
                vault=_FakeVault(),
                http_client=http,
            )
        )
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["results"][0]["error_code"], "facebook_token_identity_mismatch")
        http.post.assert_not_awaited()

    def test_instagram_token_identity_mismatch_blocks_publish(self):
        sb = _make_multi_account_supabase(
            [
                {
                    "id": "ig-owned",
                    "owner_user_id": OWNER_ID,
                    "platform": "instagram",
                    "external_account_id": "ig-owned-1",
                    "account_name": "owned_ig",
                    "connection_status": "connected",
                    "access_token_ciphertext": "wrong-ig-token",
                }
            ],
            media={"id": "m1", "storage_path": "owner/pic.jpg", "mime_type": "image/jpeg"},
        )
        http = MagicMock()
        http.get = AsyncMock(return_value=_ok({"id": "ig-other-999", "username": "other_ig"}))
        http.post = AsyncMock()
        res = asyncio.run(
            execute_live_publish_now(
                supabase=sb,
                owner_user_id=OWNER_ID,
                platforms=["instagram"],
                title="IG token mismatch",
                caption="اختبار عدم تطابق توكن إنستغرام",
                media_asset_id="m1",
                instagram_post_type="image",
                instagram_account_id="ig-owned-1",
                confirm_live=True,
                allowed_owner_ids=[OWNER_ID],
                vault=_FakeVault(),
                http_client=http,
            )
        )
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["results"][0]["error_code"], "instagram_token_identity_mismatch")
        http.post.assert_not_awaited()

    def test_worker_load_meta_credentials_selects_requested_account_and_rejects_unauthorized(self):
        class _Repo:
            def list_meta_credentials(self, _owner, _platforms):
                return [
                    {
                        "platform": "facebook",
                        "external_account_id": "fb-1",
                        "account_name": "Page 1",
                        "connection_status": "connected",
                        "access_token_ciphertext": "tok-1",
                        "granted_scopes": list(FB_SCOPES),
                        "token_expires_at": None,
                    },
                    {
                        "platform": "facebook",
                        "external_account_id": "fb-2",
                        "account_name": "Page 2",
                        "connection_status": "connected",
                        "access_token_ciphertext": "tok-2",
                        "granted_scopes": list(FB_SCOPES),
                        "token_expires_at": None,
                    },
                ]

        creds = load_meta_credentials(
            _Repo(),
            OWNER_ID,
            vault=_FakeVault(),
            platforms=("facebook",),
            expected_account_ids={"facebook": "fb-2"},
            allowed_owner_ids=(OWNER_ID,),
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(creds["facebook"].external_account_id, "fb-2")

        with self.assertRaises(MetaCredentialError) as mismatch_ctx:
            load_meta_credentials(
                _Repo(),
                OWNER_ID,
                vault=_FakeVault(),
                platforms=("facebook",),
                expected_account_ids={"facebook": "fb-unauthorized"},
                allowed_owner_ids=(OWNER_ID,),
                now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc),
            )
        self.assertEqual(mismatch_ctx.exception.error_code, "facebook_page_mismatch")

    def _make_live_job(self, platform: str, draft_snapshot: dict, media_asset_id: str | None = None) -> dict:
        target_key = "facebook_news_publish" if platform == "facebook" else "instagram_reels_publish"
        scheduled_for = "2027-01-02T12:00:00+00:00"
        draft_snapshot = dict(draft_snapshot, scheduled_for=scheduled_for)
        approval_id = "33333333-3333-4333-8333-333333333333"
        fingerprint = "a" * 64
        preflight_key = "b" * 64
        return {
            "id": f"job-{platform}-1",
            "owner_user_id": OWNER_ID,
            "platform": platform,
            "target_key": target_key,
            "status": "publishing",
            "execution_mode": "live",
            "approval_id": approval_id,
            "draft_id": f"draft-{platform}-1",
            "payload_fingerprint": fingerprint,
            "media_asset_id": media_asset_id,
            "scheduled_for": scheduled_for,
            "_schedule_rows": [{
                "owner_user_id": OWNER_ID,
                "target_key": target_key,
                "enabled": True,
                "execution_mode": "live",
                "require_approval": True,
                "timezone": "Asia/Amman",
                "approval_mode": "manual",
            }],
            "payload": {
                "schema_version": 1,
                "snapshot_source": "studio_approval",
                "execution_mode": "live",
                "platform": platform,
                "target_key": target_key,
                "approval_id": approval_id,
                "draft_id": f"draft-{platform}-1",
                "preflight_idempotency_key": preflight_key,
                "payload_fingerprint": fingerprint,
                "media_asset_id": media_asset_id,
                "scheduled_for": scheduled_for,
                "draft_snapshot": draft_snapshot,
            },
        }

    def test_scheduled_facebook_publisher_verifies_token_identity_before_posting(self):
        draft_snapshot = {
            "master_text": "خبر تجريبي",
            "target_platforms": ["facebook"],
            "media": {"media_type": "none"},
            "variants": {
                "facebook": {
                    "facebook_page_id": "fb-dynamic-77",
                    "message": "خبر تجريبي",
                    "post_type": "text",
                }
            },
        }
        job = self._make_live_job("facebook", draft_snapshot)
        cred = MetaCredential(
            platform="facebook",
            external_account_id="fb-dynamic-77",
            account_name="Dynamic Page 77",
            access_token="tok-77",
            granted_scopes=FB_SCOPES,
        )
        # Mismatched Graph API token identity -> fails closed before any POST
        bad_graph = _LiveFakeGraphClient([{"id": "fb-wrong-99", "name": "Wrong Page"}])
        publisher = FacebookPublisher(lambda: cred, graph_client=bad_graph, execution_mode="live")
        with self.assertRaisesRegex(PublisherError, "facebook_token_identity_mismatch"):
            publisher.handle(job, OWNER_ID)
        self.assertEqual(len(bad_graph.calls), 1)
        self.assertEqual(bad_graph.calls[0][0], "GET")

        # Matching Graph API token identity -> publishes to dynamic page ID
        good_graph = _LiveFakeGraphClient([
            {"id": "fb-dynamic-77", "name": "Dynamic Page 77"},
            {"id": "fb-post-77"},
            {"id": "fb-post-77", "from": {"id": "fb-dynamic-77"}, "permalink_url": "https://facebook.com/fb-post-77"},
        ])
        ok_publisher = FacebookPublisher(lambda: cred, graph_client=good_graph, execution_mode="live")
        result = ok_publisher.handle(job, OWNER_ID)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["platform_media_id"], "fb-post-77")
        self.assertEqual(good_graph.calls[1][1], "/fb-dynamic-77/feed")

    def test_scheduled_instagram_publisher_verifies_token_identity_before_posting(self):
        asset_id = "22222222-2222-4222-8222-222222222222"
        draft_snapshot = {
            "master_text": "ريل تجريبي",
            "target_platforms": ["instagram"],
            "media": {
                "media_type": "video",
                "mime_type": "video/mp4",
                "asset_id": asset_id,
                "duration_sec": 15,
                "aspect_ratio": 9 / 16,
            },
            "variants": {
                "instagram": {
                    "instagram_account_id": "ig-dynamic-88",
                    "caption": "ريل تجريبي",
                    "post_type": "reel",
                    "hashtags": [],
                }
            },
        }
        job = self._make_live_job("instagram", draft_snapshot, media_asset_id=asset_id)
        cred = MetaCredential(
            platform="instagram",
            external_account_id="ig-dynamic-88",
            account_name="dynamic_ig_88",
            access_token="tok-ig-88",
            granted_scopes=IG_SCOPES,
        )
        bad_graph = _LiveFakeGraphClient([{"id": "ig-wrong-99", "username": "wrong_ig"}])
        publisher = InstagramPublisher(
            lambda: cred,
            graph_client=bad_graph,
            execution_mode="live",
            media_url_provider=lambda _o, _a: "https://cdn.example.com/reel.mp4",
            poll_interval_seconds=0,
        )
        with self.assertRaisesRegex(PublisherError, "instagram_token_identity_mismatch"):
            publisher.handle(job, OWNER_ID)
        self.assertEqual(len(bad_graph.calls), 1)
        self.assertEqual(bad_graph.calls[0][0], "GET")

    def test_capabilities_expose_multiple_connected_meta_accounts(self):
        caps = build_platform_capabilities([
            {
                "platform": "facebook",
                "external_account_id": "fb-1",
                "account_name": "Page One",
                "connection_status": "connected",
                "granted_scopes": ["pages_manage_posts"],
            },
            {
                "platform": "facebook",
                "external_account_id": "fb-2",
                "account_name": "Page Two",
                "connection_status": "connected",
                "granted_scopes": ["pages_manage_posts"],
            },
            {
                "platform": "instagram",
                "external_account_id": "ig-1",
                "account_name": "ig_one",
                "connection_status": "connected",
                "granted_scopes": ["instagram_content_publish"],
            },
        ])
        fb_accounts = caps["platforms"]["facebook"]["accounts"]
        ig_accounts = caps["platforms"]["instagram"]["accounts"]
        self.assertEqual([a["external_account_id"] for a in fb_accounts], ["fb-1", "fb-2"])
        self.assertEqual([a["external_account_id"] for a in ig_accounts], ["ig-1"])


if __name__ == "__main__":
    unittest.main()
