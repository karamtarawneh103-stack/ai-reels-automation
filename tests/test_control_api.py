import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import HTTPException
from fastapi.testclient import TestClient
from unittest.mock import patch

from control_api.main import app, get_authenticated_context


class ControlApiTests(unittest.TestCase):
    def tearDown(self):
        app.dependency_overrides.clear()

    def test_health_endpoint_reports_liveness_only(self):
        response = TestClient(app).get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "status": "ok",
            "service": "ht-studio-control-api",
            "mode": "read-only",
        })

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
            "account_name": "HT Studio",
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
