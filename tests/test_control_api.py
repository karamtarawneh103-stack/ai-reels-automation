import unittest

from fastapi.testclient import TestClient

from control_api.main import app


class ControlApiHealthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_health_endpoint_reports_liveness_only(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "status": "ok",
            "service": "ht-studio-control-api",
            "mode": "scaffold",
        })

    def test_health_endpoint_does_not_expose_platform_credentials(self):
        response = self.client.get("/health")

        payload = response.json()
        forbidden_keys = {
            "access_token",
            "refresh_token",
            "app_secret",
            "service_role",
            "supabase_key",
        }
        self.assertTrue(forbidden_keys.isdisjoint(payload.keys()))


if __name__ == "__main__":
    unittest.main()
