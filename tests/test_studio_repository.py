from __future__ import annotations

import unittest
from datetime import datetime, timezone

from control_api.studio_models import PreflightReport, StudioPostPayload
from control_api.studio_repository import SupabaseStudioRepository


class Result:
    def __init__(self, data):
        self.data = data


class FakeQuery:
    def __init__(self, client, table):
        self.client = client
        self.table_name = table
        self.ops = []

    def select(self, value):
        self.ops.append(("select", value))
        return self

    def eq(self, key, value):
        self.ops.append(("eq", key, value))
        return self

    def order(self, key, desc=False):
        self.ops.append(("order", key, desc))
        return self

    def limit(self, value):
        self.ops.append(("limit", value))
        return self

    def execute(self):
        self.client.queries.append((self.table_name, self.ops))
        return Result(self.client.query_data.get(self.table_name, []))


class FakeRPC:
    def __init__(self, client, name, args):
        self.client = client
        self.name = name
        self.args = args

    def execute(self):
        self.client.rpcs.append((self.name, self.args))
        return Result(self.client.rpc_data.get(self.name, {}))


class FakeClient:
    def __init__(self):
        self.queries = []
        self.rpcs = []
        self.query_data = {}
        self.rpc_data = {}

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, name, args):
        return FakeRPC(self, name, args)


def sample_payload():
    return StudioPostPayload.model_validate({
        "master_text": "Real content",
        "target_platforms": ["facebook", "instagram"],
        "scheduled_for": "2026-12-25T10:00:00+00:00",
        "media": {
            "media_type": "none",
            "asset_id": None,
            "mime_type": None,
            "size_mb": None,
            "duration_sec": None,
            "aspect_ratio": None,
            "has_public_url": False,
            "item_count": None,
        },
        "variants": {
            "facebook": {"message": "Facebook text", "post_type": "text", "link_url": None, "first_comment": None},
            "instagram": {"caption": "Instagram caption", "post_type": "feed", "hashtags": [], "has_cover": False},
        },
    })


class StudioRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.repo = SupabaseStudioRepository(self.client)

    def test_list_drafts_is_owner_scoped_and_excludes_archived(self):
        self.client.query_data["studio_drafts"] = [{"id": "draft-1"}]
        result = self.repo.list_drafts("owner-1")
        self.assertEqual(result, [{"id": "draft-1"}])
        _, ops = self.client.queries[-1]
        self.assertIn(("eq", "owner_user_id", "owner-1"), ops)
        self.assertIn(("eq", "status", "draft"), ops)

    def test_save_draft_uses_sha256_and_atomic_rpc(self):
        self.client.rpc_data["save_studio_draft"] = {"id": "draft-1", "status": "draft"}
        result = self.repo.save_draft("owner-1", {
            "id": "draft-1",
            "title": "Title",
            "asset_url": None,
            "payload": sample_payload().model_dump(mode="json"),
        })
        self.assertEqual(result["id"], "draft-1")
        name, args = self.client.rpcs[-1]
        self.assertEqual(name, "save_studio_draft")
        self.assertEqual(args["p_owner_user_id"], "owner-1")
        self.assertRegex(args["p_payload_fingerprint"], r"^[0-9a-f]{64}$")
        self.assertIsNone(args["p_media_asset_id"])

    def test_create_approval_binds_owner_draft_and_preflight_key(self):
        payload = sample_payload()
        report = PreflightReport(
            overall_status="ready_for_dry_run",
            simulation_status="ready",
            idempotency_key="a" * 64,
            results=[],
        )
        checked = datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc)
        self.client.rpc_data["create_studio_approval"] = {"id": "approval-1", "status": "pending"}
        result = self.repo.create_approval("owner-1", "draft-1", payload, report, checked)
        self.assertEqual(result["status"], "pending")
        name, args = self.client.rpcs[-1]
        self.assertEqual(name, "create_studio_approval")
        self.assertEqual(args["p_owner_user_id"], "owner-1")
        self.assertEqual(args["p_draft_id"], "draft-1")
        self.assertEqual(args["p_preflight_idempotency_key"], "a" * 64)
        self.assertRegex(args["p_idempotency_key"], r"^[0-9a-f]{64}$")
        self.assertEqual(args["p_target_platforms"], ["facebook", "instagram"])

    def test_rejection_does_not_require_a_preflight_timestamp(self):
        self.client.rpc_data["decide_studio_approval"] = {"status": "rejected"}
        result = self.repo.decide_approval("owner-1", "approval-1", "rejected", None, "Not ready")
        self.assertEqual(result["status"], "rejected")
        name, args = self.client.rpcs[-1]
        self.assertEqual(name, "decide_studio_approval")
        self.assertIsNone(args["p_preflight_checked_at"])

    def test_publish_job_limit_is_bounded(self):
        self.client.query_data["studio_publish_jobs"] = []
        self.repo.list_publish_jobs("owner-1", 5000)
        _, ops = self.client.queries[-1]
        self.assertIn(("limit", 500), ops)

    def test_schedule_save_uses_single_atomic_rpc(self):
        self.client.rpc_data["save_studio_automation_schedule"] = {"target_key": "facebook_news_generate", "enabled": False}
        result = self.repo.save_schedule({"p_owner_user_id": "owner-1", "p_target_key": "facebook_news_generate", "p_enabled": False})
        self.assertEqual(result["target_key"], "facebook_news_generate")
        self.assertEqual(self.client.rpcs[-1][0], "save_studio_automation_schedule")


if __name__ == "__main__":
    unittest.main()
