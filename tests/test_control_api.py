import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import HTTPException
from fastapi.testclient import TestClient
from unittest.mock import patch

from control_api.main import app, get_authenticated_context


class ControlApiTests(unittest.TestCase):
    def tearDown(self):
        app.dependency_overrides.clear()

    def test_preflight_preserves_media_validation_http_error(self):
        from control_api.main import studio_preflight
        user = SimpleNamespace(id="user-A")
        client = MagicMock()
        payload = MagicMock()
        error = HTTPException(status_code=422, detail="invalid media")
        app.dependency_overrides[get_authenticated_context] = lambda: (user, client)
        with patch("control_api.main._validate_studio_media_asset", new_callable=AsyncMock, side_effect=error):
            with self.assertRaises(HTTPException) as raised:
                import asyncio
                asyncio.run(studio_preflight(payload, None, (user, client)))
        self.assertEqual(raised.exception.status_code, 422)

    def test_dry_run_preserves_media_validation_http_error(self):
        from control_api.main import studio_dry_run
        user = SimpleNamespace(id="user-A")
        client = MagicMock()
        payload = MagicMock()
        error = HTTPException(status_code=422, detail="invalid media")
        with patch("control_api.main._validate_studio_media_asset", new_callable=AsyncMock, side_effect=error):
            with self.assertRaises(HTTPException) as raised:
                import asyncio
                asyncio.run(studio_dry_run(payload, (user, client)))
        self.assertEqual(raised.exception.status_code, 422)

    def test_health_endpoint_reports_liveness_only(self):
        response = TestClient(app).get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "status": "ok",
            "service": "ht-studio-control-api",
            "mode": "publishing",
        })

    def test_api_docs_and_schema_are_not_public_by_default(self):
        client = TestClient(app)
        self.assertEqual(client.get("/api/docs").status_code, 404)
        self.assertEqual(client.get("/openapi.json").status_code, 404)
        self.assertEqual(client.get("/redoc").status_code, 404)

    def test_favicon_is_a_real_icon(self):
        response = TestClient(app).get("/favicon.ico")
        self.assertEqual(response.status_code, 200)
        self.assertIn("image/svg+xml", response.headers.get("content-type", ""))
        self.assertIn("<svg", response.text)

    def test_health_endpoint_does_not_expose_platform_credentials(self):
        response = TestClient(app).get("/health")
        forbidden = {
            "access_token", "refresh_token", "app_secret",
            "service_role", "supabase_key",
        }
        self.assertTrue(forbidden.isdisjoint(response.json().keys()))

    def test_connections_requires_bearer_token_before_service_configuration(self):
        response = TestClient(app).get("/api/v1/connections")
        self.assertEqual(response.status_code, 401)

    def test_invalid_bearer_token_is_rejected(self):
        client = MagicMock()
        client.auth.get_user.side_effect = RuntimeError("invalid token")
        with patch("control_api.main.get_supabase_client", return_value=client):
            response = TestClient(app).get(
                "/api/v1/connections",
                headers={"Authorization": "Bearer invalid-token"},
            )
        self.assertEqual(response.status_code, 401)

    def test_an_unreachable_auth_service_is_a_503_not_an_invalid_token(self):
        import httpx

        class AuthRetryableError(Exception):
            pass

        class AuthApiError(Exception):
            def __init__(self, status):
                super().__init__("auth")
                self.status = status

        cases = [
            (httpx.ConnectTimeout("timeout"), 503), (httpx.ReadError("reset"), 503), (AuthRetryableError("x"), 503),
            (AuthApiError(429), 503), (AuthApiError(502), 503),
            (AuthApiError(401), 401), (AuthApiError(403), 401), (ValueError("no user"), 401),
        ]
        for error, expected in cases:
            client = MagicMock()
            client.auth.get_user.side_effect = error
            with patch("control_api.main.get_supabase_client", return_value=client), self.assertLogs("control_api.main", level="WARNING"):
                response = TestClient(app).get("/api/v1/connections", headers={"Authorization": "Bearer some-token"})
            self.assertEqual(response.status_code, expected, repr(error))
            if expected == 503:
                self.assertEqual(response.headers.get("retry-after"), "2")
                self.assertNotIn("some-token", response.text)

    def _authenticated_supabase_client(self, user_id):
        query = MagicMock()
        query.select.return_value = query
        query.eq.return_value = query
        query.order.return_value = query
        query.execute.return_value = SimpleNamespace(data=[])
        client = MagicMock()
        client.auth.get_user.return_value = SimpleNamespace(user=SimpleNamespace(id=user_id))
        client.table.return_value = query
        return client

    def test_owner_allowlist_allows_only_the_configured_owner(self):
        owner_id = "b969d0e5-035d-40db-a38f-3e3dda783936"
        client = self._authenticated_supabase_client(owner_id)
        with patch("control_api.main.get_supabase_client", return_value=client), patch.dict(
            "os.environ", {"HT_STUDIO_ALLOWED_USER_IDS": owner_id}
        ):
            response = TestClient(app).get(
                "/api/v1/connections",
                headers={"Authorization": "Bearer valid-token"},
            )
        self.assertEqual(response.status_code, 200)

    def test_owner_allowlist_normalizes_uuid_whitespace_and_case(self):
        owner_id = "b969d0e5-035d-40db-a38f-3e3dda783936"
        client = self._authenticated_supabase_client(owner_id.upper())
        configured = f"  {owner_id.upper()}  "
        with patch("control_api.main.get_supabase_client", return_value=client), patch.dict(
            "os.environ", {"HT_STUDIO_ALLOWED_USER_IDS": configured}
        ):
            response = TestClient(app).get(
                "/api/v1/connections",
                headers={"Authorization": "Bearer valid-token"},
            )
        self.assertEqual(response.status_code, 200)

    def test_non_owner_authenticated_user_is_forbidden(self):
        client = self._authenticated_supabase_client("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
        with patch("control_api.main.get_supabase_client", return_value=client), patch.dict(
            "os.environ", {"HT_STUDIO_ALLOWED_USER_IDS": "b969d0e5-035d-40db-a38f-3e3dda783936"}
        ):
            response = TestClient(app).get(
                "/api/v1/connections",
                headers={"Authorization": "Bearer valid-token"},
            )
        self.assertEqual(response.status_code, 403)

    def test_missing_owner_allowlist_fails_closed(self):
        client = self._authenticated_supabase_client("b969d0e5-035d-40db-a38f-3e3dda783936")
        with patch("control_api.main.get_supabase_client", return_value=client), patch.dict(
            "os.environ", {"HT_STUDIO_ALLOWED_USER_IDS": ""}
        ):
            response = TestClient(app).get(
                "/api/v1/connections",
                headers={"Authorization": "Bearer valid-token"},
            )
        self.assertEqual(response.status_code, 503)

    def test_malformed_owner_allowlist_fails_closed(self):
        client = self._authenticated_supabase_client("b969d0e5-035d-40db-a38f-3e3dda783936")
        with patch("control_api.main.get_supabase_client", return_value=client), patch.dict(
            "os.environ", {"HT_STUDIO_ALLOWED_USER_IDS": "not-a-uuid"}
        ):
            response = TestClient(app).get(
                "/api/v1/connections",
                headers={"Authorization": "Bearer valid-token"},
            )
        self.assertEqual(response.status_code, 503)

    def test_oauth_callback_fails_closed_without_owner_allowlist(self):
        with patch.dict("os.environ", {"HT_STUDIO_ALLOWED_USER_IDS": ""}):
            response = TestClient(app).get("/api/v1/oauth/youtube/callback")
        self.assertEqual(response.status_code, 503)

    def test_oauth_callback_consumes_unlisted_owner_state_without_exchanging_code(self):
        allowed_owner = "b969d0e5-035d-40db-a38f-3e3dda783936"
        unlisted_owner = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        callback_uri = "https://example.com/oauth/callback"
        candidate = {
            "owner_user_id": unlisted_owner,
            "platform": "youtube",
            "redirect_uri": callback_uri,
            "expires_at": "2026-12-18T02:00:00+00:00",
            "consumed_at": None,
        }
        lookup = MagicMock()
        lookup.select.return_value = lookup
        lookup.eq.return_value = lookup
        lookup.limit.return_value = lookup
        lookup.execute.return_value = SimpleNamespace(data=[candidate])
        consume = MagicMock()
        for method in ("update", "eq", "is_", "gt", "select"):
            getattr(consume, method).return_value = consume
        consume.execute.return_value = SimpleNamespace(data=[candidate])
        supabase = MagicMock()
        supabase.table.side_effect = [lookup, consume]
        with patch("control_api.main.get_supabase_client", return_value=supabase), patch(
            "control_api.main.load_provider_config",
            return_value=SimpleNamespace(redirect_uri=callback_uri),
        ), patch("control_api.main.exchange_authorization_code", new_callable=AsyncMock) as exchange, patch.dict(
            "os.environ", {"HT_STUDIO_ALLOWED_USER_IDS": allowed_owner}
        ):
            response = TestClient(app).get(
                "/api/v1/oauth/youtube/callback",
                params={"code": "authorization-code", "state": "x" * 40},
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 303)
        self.assertIn("oauth=access_denied", response.headers["location"])
        exchange.assert_not_awaited()
        self.assertEqual(supabase.table.call_count, 2)
        self.assertTrue(all(call.args[0] == "oauth_states" for call in supabase.table.call_args_list))

    def test_service_configuration_failure_is_not_misreported_as_auth_failure(self):
        unavailable = HTTPException(status_code=503, detail="Account service is not configured.")
        with patch("control_api.main.get_supabase_client", side_effect=unavailable):
            response = TestClient(app).get(
                "/api/v1/connections",
                headers={"Authorization": "Bearer valid-looking-token"},
            )
        self.assertEqual(response.status_code, 503)

    def test_connections_returns_only_safe_owner_scoped_fields(self):
        query = MagicMock()
        query.select.return_value = query
        query.eq.return_value = query
        query.order.return_value = query
        query.execute.return_value = SimpleNamespace(data=[{
            "id": "connection-1",
            "platform": "instagram",
            "external_account_id": "17841403590067206",
            "account_name": "hatemalitarawneh",
            "connection_status": "connected",
        }])
        client = MagicMock()
        client.table.return_value = query
        user = SimpleNamespace(id="auth-user-123")
        app.dependency_overrides[get_authenticated_context] = lambda: (user, client)

        response = TestClient(app).get(
            "/api/v1/connections",
            headers={"Authorization": "Bearer test-token"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        query.eq.assert_called_once_with("owner_user_id", "auth-user-123")
        selected = query.select.call_args.args[0]
        self.assertNotIn("access_token", selected)
        self.assertNotIn("ciphertext", selected)


    def test_connections_hides_unapproved_facebook_and_instagram_accounts(self):
        rows = [
            {"id": "ig-approved", "platform": "instagram", "external_account_id": "17841403590067206"},
            {"id": "ig-extra", "platform": "instagram", "external_account_id": "17841400000000000"},
            {"id": "fb-approved", "platform": "facebook", "external_account_id": "1626432154290530"},
            {"id": "fb-extra", "platform": "facebook", "external_account_id": "1111111111111111"},
        ]
        query = MagicMock()
        query.select.return_value = query
        query.eq.return_value = query
        query.order.return_value = query
        query.execute.return_value = SimpleNamespace(data=rows)
        client = MagicMock()
        client.table.return_value = query
        user = SimpleNamespace(id="auth-user-123")
        app.dependency_overrides[get_authenticated_context] = lambda: (user, client)

        response = TestClient(app).get(
            "/api/v1/connections",
            headers={"Authorization": "Bearer test-token"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {row["id"] for row in response.json()["connections"]},
            {"ig-approved", "fb-approved"},
        )

    def test_connections_does_not_return_other_users_data(self):
        query = MagicMock()
        query.select.return_value = query
        query.eq.return_value = query
        query.order.return_value = query
        query.execute.return_value = SimpleNamespace(data=[])
        client = MagicMock()
        client.table.return_value = query
        user = SimpleNamespace(id="user-A")
        app.dependency_overrides[get_authenticated_context] = lambda: (user, client)

        response = TestClient(app).get(
            "/api/v1/connections",
            headers={"Authorization": "Bearer test-token"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"connections": [], "count": 0})
        query.eq.assert_called_once_with("owner_user_id", "user-A")


if __name__ == "__main__":
    unittest.main()
