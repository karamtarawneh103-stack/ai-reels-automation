import asyncio
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from control_api.main import app, get_authenticated_context

from control_api import account_verification as verification


OWNER_ID = str(uuid.UUID("00000000-0000-4000-8000-000000000001"))


class FakeQuery:
    def __init__(self, database):
        self.database = database
        self.filters = {}
        self.update_values = None

    def select(self, *_args, **_kwargs):
        return self

    def update(self, values):
        self.update_values = dict(values)
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def execute(self):
        if self.update_values is not None:
            for row in self.database.rows:
                if all(row.get(key) == value for key, value in self.filters.items()):
                    row.update(self.update_values)
            return SimpleNamespace(data=[])
        rows = [
            row for row in self.database.rows
            if all(row.get(key) == value for key, value in self.filters.items())
        ]
        return SimpleNamespace(data=rows[:1])


class FakeSupabase:
    def __init__(self, rows):
        self.rows = rows

    def table(self, name):
        if name != "platform_connections":
            raise AssertionError(f"Unexpected table: {name}")
        return FakeQuery(self)


class FakeVault:
    def decrypt(self, ciphertext):
        if ciphertext != "encrypted-access-token":
            raise ValueError("Unexpected ciphertext")
        return "provider-secret-token"


def connection_row(platform="youtube", **overrides):
    row = {
        "id": "connection-1",
        "owner_user_id": OWNER_ID,
        "platform": platform,
        "external_account_id": {
            "youtube": "UC123",
            "facebook": verification.FACEBOOK_PAGE_ID,
            "instagram": "ig-123",
        }[platform],
        "account_name": "HT Studio Account",
        "connection_status": "connected",
        "access_token_ciphertext": "encrypted-access-token",
        "refresh_token_ciphertext": "encrypted-refresh-token" if platform == "youtube" else None,
        "token_expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "last_verified_at": None,
        "last_error_code": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    row.update(overrides)
    return row


class AccountVerificationTests(unittest.TestCase):
    def setUp(self):
        verification.reset_verification_state()
        self.addCleanup(verification.reset_verification_state)

    def _patch_vault(self):
        return patch("control_api.account_verification.TokenVault", FakeVault)

    def _patch_client(self, handler):
        return patch(
            "control_api.account_verification.create_provider_http_client",
            side_effect=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(handler), timeout=5.0
            ),
        )

    def test_youtube_success_uses_one_request_and_memory_cache(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"items": [{
                "id": "UC123", "snippet": {"title": "HT Studio"}
            }]})

        database = FakeSupabase([connection_row()])
        with self._patch_vault(), self._patch_client(handler):
            first = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))
            second = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))

        self.assertEqual(first["connection_state"], "verified")
        self.assertEqual(first["publish_capability"], "disabled_by_config")
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("provider-secret-token", str(first))
        self.assertTrue(database.rows[0]["last_verified_at"])

    def test_database_last_verified_at_restores_cache_after_memory_reset(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"items": [{
                "id": "UC123", "snippet": {"title": "HT Studio"}
            }]})

        database = FakeSupabase([connection_row()])
        with self._patch_vault(), self._patch_client(handler):
            first = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))
            verification.reset_verification_state()
            second = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))

        self.assertEqual(first["connection_state"], "verified")
        self.assertEqual(second["connection_state"], "verified")
        self.assertTrue(second["cached"])
        self.assertEqual(len(calls), 1)

    def test_concurrent_requests_share_one_provider_call(self):
        database = FakeSupabase([connection_row()])
        calls = {"count": 0}

        async def fake_youtube(_token, *, client=None):
            calls["count"] += 1
            await asyncio.sleep(0.04)
            return {"status": "connected", "accounts": [{
                "external_account_id": "UC123", "account_name": "HT Studio"
            }]}

        async def run():
            with self._patch_vault(), self._patch_client(lambda request: httpx.Response(200)):
                with patch("control_api.account_verification.verify_youtube_identity", fake_youtube):
                    return await asyncio.gather(
                        verification.verify_account_connection(OWNER_ID, "youtube", database),
                        verification.verify_account_connection(OWNER_ID, "youtube", database),
                    )

        first, second = asyncio.run(run())
        self.assertEqual(calls["count"], 1)
        self.assertEqual(first["connection_state"], "verified")
        self.assertEqual(second["connection_state"], "verified")
        self.assertTrue(first["cached"] or second["cached"])

    def test_expired_youtube_token_with_refresh_token_auto_refreshes_and_verifies(self):
        row = connection_row(token_expires_at=(datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat())
        database = FakeSupabase([row])
        seen_tokens = []

        async def fake_refresh(**kwargs):
            self.assertTrue(kwargs.get("require_refresh_token"))
            return "fresh-youtube-access-token"

        async def fake_youtube(token, *, client=None):
            seen_tokens.append(token)
            return {"status": "connected", "accounts": [{
                "external_account_id": "UC123", "account_name": "HT STUDIO DESIGN"
            }]}

        with (
            self._patch_vault(),
            self._patch_client(lambda request: httpx.Response(200)),
            patch("control_api.account_verification.ensure_fresh_youtube_access_token", fake_refresh),
            patch("control_api.account_verification.verify_youtube_identity", fake_youtube),
        ):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))

        self.assertEqual(seen_tokens, ["fresh-youtube-access-token"])
        self.assertEqual(result["connection_state"], "verified")
        self.assertIsNone(result["error_code"])
        self.assertEqual(result["account_name"], "HT STUDIO DESIGN")

    def test_expired_youtube_token_invalid_grant_marks_needs_reconnect(self):
        from control_api.youtube_auth import YouTubeTokenRefreshError

        row = connection_row(token_expires_at=(datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat())
        database = FakeSupabase([row])

        async def fake_refresh(**_kwargs):
            raise YouTubeTokenRefreshError("invalid_grant", "Revoked.", retryable=False)

        with (
            self._patch_vault(),
            patch("control_api.account_verification.ensure_fresh_youtube_access_token", fake_refresh),
        ):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))

        self.assertEqual(result["connection_state"], "needs_reconnect")
        self.assertEqual(result["error_code"], "invalid_grant")
        self.assertEqual(database.rows[0]["connection_status"], "reauthorization_required")

    def test_expired_youtube_token_network_error_returns_temp_error(self):
        from control_api.youtube_auth import YouTubeTokenRefreshError

        row = connection_row(token_expires_at=(datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat())
        database = FakeSupabase([row])

        async def fake_refresh(**_kwargs):
            raise YouTubeTokenRefreshError("network_error", "Transient.", retryable=True)

        with (
            self._patch_vault(),
            patch("control_api.account_verification.ensure_fresh_youtube_access_token", fake_refresh),
        ):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))

        self.assertEqual(result["connection_state"], "temp_error")
        self.assertEqual(result["error_code"], "network_error")
        self.assertFalse(result["persisted"])

    def test_facebook_uses_one_page_object_request(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"id": verification.FACEBOOK_PAGE_ID, "name": "Nashmi Online"})

        database = FakeSupabase([connection_row("facebook")])
        with patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"}), self._patch_vault(), self._patch_client(handler):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "facebook", database))

        self.assertEqual(result["connection_state"], "verified")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].url.path.endswith("/" + verification.FACEBOOK_PAGE_ID))
        self.assertEqual(calls[0].url.params.get("fields"), "id,name")
        self.assertEqual(calls[0].headers["Authorization"], "Bearer provider-secret-token")
        self.assertNotIn("provider-secret-token", str(result))

    def test_instagram_uses_one_instagram_object_request(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"id": "ig-123", "username": "htstudio"})

        database = FakeSupabase([connection_row("instagram")])
        with patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"}), self._patch_vault(), self._patch_client(handler):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "instagram", database))

        self.assertEqual(result["connection_state"], "verified")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].url.path.endswith("/ig-123"))
        self.assertEqual(calls[0].url.params.get("fields"), "id,username")
        self.assertEqual(calls[0].headers["Authorization"], "Bearer provider-secret-token")

    def test_permission_missing_is_persisted_and_restored_from_database(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(403, json={"error": {"code": 10, "message": "Permission denied"}})

        database = FakeSupabase([connection_row("facebook")])
        with patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"}), self._patch_vault(), self._patch_client(handler):
            first = asyncio.run(verification.verify_account_connection(OWNER_ID, "facebook", database))
            verification.reset_verification_state()
            second = asyncio.run(verification.verify_account_connection(OWNER_ID, "facebook", database))

        self.assertEqual(first["connection_state"], "permission_missing")
        self.assertEqual(database.rows[0]["connection_status"], "connected")
        self.assertEqual(database.rows[0]["last_error_code"], "provider_permission_denied")
        self.assertEqual(second["connection_state"], "permission_missing")
        self.assertTrue(second["cached"])
        self.assertEqual(len(calls), 1)

    def test_asset_unavailable_does_not_revoke_or_delete_connection(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(404, json={"error": {"code": 100, "message": "Object not found"}})

        database = FakeSupabase([connection_row("instagram")])
        with patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"}), self._patch_vault(), self._patch_client(handler):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "instagram", database))

        self.assertEqual(result["connection_state"], "asset_unavailable")
        self.assertEqual(database.rows[0]["connection_status"], "connected")
        self.assertEqual(database.rows[0]["last_error_code"], "asset_not_found")
        self.assertEqual(len(calls), 1)

    def test_missing_external_account_id_returns_asset_unavailable_without_provider_call(self):
        row = connection_row("instagram", external_account_id=None)
        database = FakeSupabase([row])

        def forbidden_call():
            raise AssertionError("Missing asset IDs must not trigger provider requests.")

        with patch("control_api.account_verification.TokenVault", side_effect=AssertionError("No token decryption is needed.")), patch(
            "control_api.account_verification.create_provider_http_client", forbidden_call
        ):
            first = asyncio.run(verification.verify_account_connection(OWNER_ID, "instagram", database))
            verification.reset_verification_state()
            second = asyncio.run(verification.verify_account_connection(OWNER_ID, "instagram", database))

        self.assertEqual(first["connection_state"], "asset_unavailable")
        self.assertEqual(first["error_code"], "asset_id_missing")
        self.assertEqual(second["connection_state"], "asset_unavailable")
        self.assertTrue(second["cached"])
        self.assertEqual(row["connection_status"], "connected")
        self.assertEqual(row["last_error_code"], "asset_id_missing")

    def test_token_decryption_failure_returns_safe_temporary_error_without_provider_call(self):
        database = FakeSupabase([connection_row()])

        def forbidden_call():
            raise AssertionError("A provider request must not run after token decryption fails.")

        with patch("control_api.account_verification.TokenVault", side_effect=ValueError("key unavailable")), patch(
            "control_api.account_verification.create_provider_http_client", forbidden_call
        ):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))

        self.assertEqual(result["connection_state"], "temp_error")
        self.assertEqual(result["error_code"], "token_decryption_unavailable")
        self.assertFalse(result["persisted"])
        self.assertNotIn("key unavailable", str(result))
        self.assertIsNone(database.rows[0]["last_verified_at"])

    def test_temporary_error_does_not_overwrite_last_verified_or_last_error(self):
        previous_check = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        row = connection_row(
            "facebook",
            last_verified_at=previous_check,
            last_error_code="asset_not_found",
        )
        database = FakeSupabase([row])

        def handler(request):
            raise httpx.ReadTimeout("mock timeout")

        with patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"}), self._patch_vault(), self._patch_client(handler):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "facebook", database))

        self.assertEqual(result["connection_state"], "temp_error")
        self.assertEqual(row["last_verified_at"], previous_check)
        self.assertEqual(row["last_error_code"], "asset_not_found")
        self.assertEqual(row["connection_status"], "connected")

    def test_temporary_provider_error_uses_30_second_memory_cache(self):
        calls = []

        def handler(request):
            calls.append(request)
            raise httpx.ReadTimeout("mock timeout")

        database = FakeSupabase([connection_row("facebook")])
        with patch.dict("os.environ", {"META_GRAPH_VERSION": "v27.0"}), self._patch_vault(), self._patch_client(handler):
            first = asyncio.run(verification.verify_account_connection(OWNER_ID, "facebook", database))
            second = asyncio.run(verification.verify_account_connection(OWNER_ID, "facebook", database))

        self.assertEqual(first["connection_state"], "temp_error")
        self.assertEqual(first["ttl_seconds"], 30)
        self.assertTrue(second["cached"])
        self.assertEqual(len(calls), 1)
        self.assertIsNone(database.rows[0]["last_error_code"])

    def test_expired_meta_token_needs_reconnect_without_provider_call(self):
        row = connection_row("facebook", token_expires_at=(datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat())
        database = FakeSupabase([row])

        def forbidden_call():
            raise AssertionError("Expired Meta tokens must not trigger a provider request.")

        with self._patch_vault(), patch("control_api.account_verification.create_provider_http_client", forbidden_call):
            result = asyncio.run(verification.verify_account_connection(OWNER_ID, "facebook", database))

        self.assertEqual(result["connection_state"], "needs_reconnect")
        self.assertEqual(row["connection_status"], "reauthorization_required")

    def test_revoked_or_missing_connection_is_disconnected_without_provider_call(self):
        for rows in ([], [connection_row("youtube", connection_status="revoked")]):
            with self.subTest(rows=rows):
                database = FakeSupabase(rows)

                def forbidden_call():
                    raise AssertionError("No provider request is allowed for disconnected accounts.")

                with patch("control_api.account_verification.create_provider_http_client", forbidden_call):
                    result = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))
                self.assertEqual(result["connection_state"], "disconnected")

    def test_authenticated_api_route_sets_private_no_store_header(self):
        database = FakeSupabase([connection_row()])

        def handler(request):
            return httpx.Response(200, json={"items": [{
                "id": "UC123", "snippet": {"title": "HT Studio"}
            }]})

        app.dependency_overrides[get_authenticated_context] = (
            lambda: (SimpleNamespace(id=OWNER_ID), database)
        )
        self.addCleanup(app.dependency_overrides.pop, get_authenticated_context, None)
        with self._patch_vault(), self._patch_client(handler), TestClient(app) as client:
            response = client.post("/api/v1/accounts/youtube/verify")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "private, no-store")
        self.assertEqual(response.json()["connection_state"], "verified")
        self.assertEqual(response.json()["publish_capability"], "disabled_by_config")
        self.assertNotIn("provider-secret-token", response.text)

    def test_disconnect_invalidation_clears_a_previous_verified_cache(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"items": [{
                "id": "UC123", "snippet": {"title": "HT Studio"}
            }]})

        database = FakeSupabase([connection_row()])
        with self._patch_vault(), self._patch_client(handler):
            first = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))
            database.rows[0]["connection_status"] = "revoked"
            verification.invalidate_verification_cache(OWNER_ID, "youtube")
            second = asyncio.run(verification.verify_account_connection(OWNER_ID, "youtube", database))

        self.assertEqual(first["connection_state"], "verified")
        self.assertEqual(second["connection_state"], "disconnected")
        self.assertEqual(len(calls), 1)

    def test_unsupported_platform_is_rejected(self):
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(verification.verify_account_connection(OWNER_ID, "tiktok", FakeSupabase([])))
        self.assertEqual(raised.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
