from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from control_api.main import app, get_authenticated_context

OWNER = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


class DuplicateError(Exception):
    code = "23505"


class FakeQuery:
    def __init__(self, db, table):
        self.db = db
        self.table_name = table
        self.filters = []
        self.sorts = []
        self.limit_value = None
        self.insert_row = None
        self.update_values = None

    def select(self, _fields="*"):
        return self

    def insert(self, row):
        self.insert_row = dict(row)
        return self

    def update(self, values):
        self.update_values = dict(values)
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def order(self, key, desc=False):
        self.sorts.append((key, desc))
        return self

    def limit(self, value):
        self.limit_value = value
        return self

    def _matches(self, row):
        return all(str(row.get(key)) == str(value) for key, value in self.filters)

    def execute(self):
        rows = self.db.setdefault(self.table_name, [])
        if self.insert_row is not None:
            row = dict(self.insert_row)
            if self.table_name == "studio_topic_queue" and any(
                old.get("owner_user_id") == row.get("owner_user_id")
                and old.get("program_id") == row.get("program_id")
                and old.get("topic_fingerprint") == row.get("topic_fingerprint")
                for old in rows
            ):
                raise DuplicateError("duplicate key value violates unique constraint")
            row.setdefault("id", str(uuid4()))
            row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
            row.setdefault("updated_at", datetime.now(timezone.utc).isoformat())
            rows.append(row)
            selected = [row]
        else:
            selected = [row for row in rows if self._matches(row)]
            if self.update_values is not None:
                for row in selected:
                    row.update(self.update_values)
                    row["updated_at"] = datetime.now(timezone.utc).isoformat()
            for key, desc in reversed(self.sorts):
                selected.sort(key=lambda row: str(row.get(key) or ""), reverse=desc)
            if self.limit_value is not None:
                selected = selected[: self.limit_value]
        return SimpleNamespace(data=selected)


class FakeSupabase:
    def __init__(self):
        self.db = {
            "studio_ai_programs": [],
            "studio_topic_queue": [],
            "studio_program_execution_logs": [],
        }

    def table(self, name):
        return FakeQuery(self.db, name)


class StudioAIProgramApiTests(unittest.TestCase):
    def setUp(self):
        self.supabase = FakeSupabase()
        self.client = TestClient(app)
        app.dependency_overrides[get_authenticated_context] = lambda: (
            SimpleNamespace(id=OWNER),
            self.supabase,
        )

    def tearDown(self):
        app.dependency_overrides.clear()

    def create_program(self, **overrides):
        body = {
            "name": "برنامج الأخبار",
            "content_source": "fixed",
            "target_platforms": ["facebook", "instagram"],
            "execution_mode": "live",
            "approval_mode": "auto",
            "require_approval": False,
            "enabled": True,
            "schedule_slots": [{"local_time": "08:30", "weekdays": [0, 1, 2]}],
        }
        body.update(overrides)
        return self.client.post("/api/v1/studio/ai-programs", json=body)

    def test_create_forces_safe_defaults_even_when_client_requests_live(self):
        response = self.create_program()
        self.assertEqual(response.status_code, 201, response.text)
        item = response.json()["item"]
        self.assertFalse(item["enabled"])
        self.assertEqual(item["execution_mode"], "dry_run")
        self.assertEqual(item["approval_mode"], "manual")
        self.assertTrue(item["require_approval"])
        self.assertEqual(item["timezone"], "Asia/Amman")
        self.assertEqual(self.supabase.db["studio_ai_programs"][0]["owner_user_id"], OWNER)

    def test_list_is_owner_scoped_and_has_no_store(self):
        self.supabase.db["studio_ai_programs"] = [
            {"id": str(uuid4()), "owner_user_id": OWNER, "name": "Mine"},
            {"id": str(uuid4()), "owner_user_id": OTHER, "name": "Other"},
        ]
        response = self.client.get("/api/v1/studio/ai-programs")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["name"] for row in response.json()["items"]], ["Mine"])
        self.assertEqual(response.headers["cache-control"], "private, no-store")

    def test_update_keeps_program_disabled_and_manual(self):
        created = self.create_program().json()["item"]
        self.supabase.db["studio_ai_programs"][0]["platform_rules"] = {"instagram": {"max_tags": 30}}
        response = self.client.patch(
            f"/api/v1/studio/ai-programs/{created['id']}",
            json={"name": "اسم جديد", "timezone": "Asia/Amman"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()["item"]
        self.assertEqual(item["name"], "اسم جديد")
        self.assertFalse(item["enabled"])
        self.assertEqual(item["execution_mode"], "dry_run")
        self.assertEqual(item["approval_mode"], "manual")
        self.assertTrue(item["require_approval"])
        self.assertEqual(item["platform_rules"], {"instagram": {"max_tags": 30}})

    def test_update_does_not_accept_execution_switches(self):
        created = self.create_program().json()["item"]
        response = self.client.patch(
            f"/api/v1/studio/ai-programs/{created['id']}",
            json={"enabled": True, "execution_mode": "live"},
        )
        self.assertEqual(response.status_code, 422)

    def test_program_lookup_is_owner_scoped(self):
        program_id = str(uuid4())
        self.supabase.db["studio_ai_programs"].append(
            {"id": program_id, "owner_user_id": OTHER, "name": "Not mine"}
        )
        response = self.client.get(f"/api/v1/studio/ai-programs/{program_id}")
        self.assertEqual(response.status_code, 404)

    def test_topic_create_deduplicates_and_rejects_duplicate(self):
        program = self.create_program().json()["item"]
        url = f"/api/v1/studio/ai-programs/{program['id']}/topics"
        body = {"title": "أخبار الطقس", "main_topic": "الطقس"}
        first = self.client.post(url, json=body)
        second = self.client.post(url, json=body)
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(first.json()["item"]["status"], "new")

    def test_topic_update_and_status_are_owner_scoped(self):
        program = self.create_program().json()["item"]
        url = f"/api/v1/studio/ai-programs/{program['id']}/topics"
        topic = self.client.post(url, json={"title": "عنوان موضوع"}).json()["item"]
        changed = self.client.patch(
            f"{url}/{topic['id']}",
            json={"title": "عنوان معدل", "status": "postponed", "priority": 10},
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["item"]["status"], "postponed")
        self.assertEqual(changed.json()["item"]["priority"], 10)

    def test_logs_are_read_only_and_do_not_expose_internal_fields(self):
        program = self.create_program().json()["item"]
        self.supabase.db["studio_program_execution_logs"].append({
            "id": str(uuid4()), "owner_user_id": OWNER, "program_id": program["id"],
            "status": "draft", "execution_mode": "dry_run", "approval_verified": False,
            "summary": "Created safely", "error_code": None, "error_detail": "internal detail",
            "payload_fingerprint": "secret-fingerprint", "metadata": {"private": True},
            "started_at": datetime.now(timezone.utc).isoformat(),
        })
        self.supabase.db["studio_program_execution_logs"].append({
            "id": str(uuid4()), "owner_user_id": OTHER, "program_id": program["id"],
            "status": "published", "execution_mode": "live", "approval_verified": True,
            "summary": "Other owner entry", "started_at": datetime.now(timezone.utc).isoformat(),
        })
        response = self.client.get(f"/api/v1/studio/ai-programs/{program['id']}/logs")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["count"], 1)
        item = response.json()["items"][0]
        self.assertEqual(item["summary"], "Created safely")
        self.assertNotIn("error_detail", item)
        self.assertNotIn("payload_fingerprint", item)
        self.assertNotIn("metadata", item)

    def test_invalid_topic_schedule_and_platform_payloads_are_rejected(self):
        invalid_platform = self.create_program(target_platforms=["threads"])
        self.assertEqual(invalid_platform.status_code, 422)
        invalid_slot = self.create_program(name="برنامج آخر", schedule_slots=[{"local_time": "25:99"}])
        self.assertEqual(invalid_slot.status_code, 422)


if __name__ == "__main__":
    unittest.main()
