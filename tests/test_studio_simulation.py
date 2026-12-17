import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from control_api.main import app, get_authenticated_context
from control_api.preflight import FACEBOOK_PAGE_ID
from control_api.studio_models import StudioPostPayload
from control_api.studio_simulation import build_studio_simulation


def simulation_connections():
    return [
        {"platform": "youtube", "external_account_id": "UC-sim", "account_name": "Channel", "connection_status": "connected", "granted_scopes": ["https://www.googleapis.com/auth/youtube.readonly"], "created_at": "2026-12-01T00:00:00+00:00"},
        {"platform": "facebook", "external_account_id": FACEBOOK_PAGE_ID, "account_name": "Page", "connection_status": "connected", "granted_scopes": ["pages_show_list", "pages_read_engagement"], "created_at": "2026-12-02T00:00:00+00:00"},
        {"platform": "instagram", "external_account_id": "IG-sim", "account_name": "Professional account", "connection_status": "connected", "granted_scopes": ["instagram_basic", "pages_show_list", "pages_read_engagement"], "created_at": "2026-12-03T00:00:00+00:00"},
    ]


def valid_payload():
    return StudioPostPayload.model_validate({
        "master_text": "Master copy",
        "target_platforms": ["youtube", "facebook", "instagram"],
        "media": {"media_type": "video", "mime_type": "video/mp4", "size_mb": 12, "duration_sec": 45, "aspect_ratio": 0.5625, "has_public_url": True},
        "variants": {
            "youtube": {"title": "Simulation title", "description": "Description", "tags": ["news"], "privacy_status": "private", "is_short": True},
            "facebook": {"message": "Facebook message", "post_type": "video"},
            "instagram": {"caption": "Instagram caption", "post_type": "reel", "hashtags": ["news"]},
        },
    })


class FakeQuery:
    def __init__(self, rows):
        self.rows = rows
        self.selected_fields = ""
        self.filters = []
        self.write_calls = []

    def select(self, fields):
        self.selected_fields = fields
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def in_(self, key, values):
        self.filters.append((key, tuple(values)))
        return self

    def order(self, key, desc=False):
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows)


class FakeSupabase:
    def __init__(self, rows):
        self.query = FakeQuery(rows)

    def table(self, name):
        assert name == "platform_connections"
        return self.query


class StudioSimulationTests(unittest.TestCase):
    def setUp(self):
        self.rows = simulation_connections()
        self.supabase = FakeSupabase(self.rows)
        self.client = TestClient(app)
        app.dependency_overrides[get_authenticated_context] = lambda: (SimpleNamespace(id="simulation-owner"), self.supabase)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_simulation_adapters_have_no_network_or_persistence_dependencies(self):
        source = Path("control_api/studio_simulation.py").read_text(encoding="utf-8")
        self.assertNotIn("import httpx", source)
        self.assertNotIn("import requests", source)
        self.assertNotIn("from supabase", source)
    def test_read_only_scopes_allow_simulation_but_not_live_publish(self):
        report = build_studio_simulation(valid_payload(), self.rows)
        body = report.model_dump(mode="json")
        self.assertEqual(body["overall_status"], "completed")
        self.assertTrue(body["simulation_only"])
        self.assertFalse(body["live_publish_ready"])
        self.assertFalse(body["publish_attempted"])
        self.assertFalse(body["external_side_effects"])
        self.assertEqual(body["external_network_requests"], 0)
        self.assertEqual(body["database_writes"], 0)
        self.assertTrue(body["retry_safe"])
        self.assertEqual(body["preflight"]["overall_status"], "blocked")
        self.assertEqual(body["preflight"]["simulation_status"], "ready")
        self.assertTrue(all(row["simulation_ready"] for row in body["preflight"]["results"]))
        self.assertEqual({row["status"] for row in body["results"]}, {"simulated"})
        self.assertEqual(len(body["results"]), 3)
        self.assertTrue(all(step["external_call"] is False for row in body["results"] for step in row["steps"]))
        self.assertTrue(body["missing_permissions"])

    def test_simulation_is_deterministic_and_retry_safe(self):
        first = build_studio_simulation(valid_payload(), self.rows)
        second = build_studio_simulation(valid_payload(), self.rows)
        self.assertEqual(first.simulation_id, second.simulation_id)
        self.assertEqual(first.idempotency_key, second.idempotency_key)
        self.assertEqual(first.results, second.results)

    def test_permission_snapshot_changes_simulation_identity(self):
        rows = simulation_connections()
        first = build_studio_simulation(valid_payload(), rows)
        rows[0]["granted_scopes"].append("https://www.googleapis.com/auth/youtube.upload")
        second = build_studio_simulation(valid_payload(), rows)
        self.assertNotEqual(first.simulation_id, second.simulation_id)
        self.assertEqual(first.idempotency_key, second.idempotency_key)

    def test_full_publish_scopes_report_readiness_without_publishing(self):
        rows = simulation_connections()
        rows[0]["granted_scopes"].append("https://www.googleapis.com/auth/youtube.upload")
        rows[1]["granted_scopes"].append("pages_manage_posts")
        rows[2]["granted_scopes"].append("instagram_content_publish")
        report = build_studio_simulation(valid_payload(), rows)
        self.assertTrue(report.live_publish_ready)
        self.assertEqual(report.overall_status, "completed")
        self.assertFalse(report.publish_attempted)
        self.assertEqual(report.external_network_requests, 0)
        self.assertEqual(report.database_writes, 0)
    def test_content_validation_errors_block_simulation(self):
        payload = valid_payload().model_copy(deep=True)
        payload.variants["youtube"].title = "T" * 101
        report = build_studio_simulation(payload, self.rows)
        self.assertEqual(report.overall_status, "blocked")
        self.assertTrue(all(result.status == "blocked" for result in report.results))
        self.assertTrue(any(result.blocking_checks for result in report.results))
        self.assertFalse(report.publish_attempted)

    def test_disconnected_account_blocks_simulation(self):
        rows = simulation_connections()
        rows[0]["connection_status"] = "revoked"
        report = build_studio_simulation(valid_payload(), rows)
        self.assertEqual(report.overall_status, "blocked")
        self.assertFalse(report.preflight.results[0].simulation_ready)
        self.assertEqual(report.results[0].steps, [])

    def test_dry_run_endpoint_is_owner_scoped_read_only_and_never_publishes(self):
        response = self.client.post("/api/v1/studio/dry-run", json=valid_payload().model_dump(mode="json"))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["overall_status"], "completed")
        self.assertEqual(body["external_network_requests"], 0)
        self.assertEqual(body["database_writes"], 0)
        self.assertFalse(body["publish_attempted"])
        self.assertIn(("owner_user_id", "simulation-owner"), self.supabase.query.filters)
        self.assertNotIn("access_token", self.supabase.query.selected_fields)
        self.assertNotIn("ciphertext", str(body))
        self.assertEqual(self.supabase.query.write_calls, [])

    def test_dry_run_endpoint_requires_authentication(self):
        app.dependency_overrides.clear()
        response = self.client.post("/api/v1/studio/dry-run", json=valid_payload().model_dump(mode="json"))
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
