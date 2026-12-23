from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from control_api.studio_models import PreflightReport, StudioPostPayload
from control_api.studio_repository import (
    ContentHistoryOwnerScopeError,
    SupabaseStudioRepository,
)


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

    def in_(self, key, values):
        self.ops.append(("in", key, tuple(values)))
        return self

    def limit(self, value):
        self.ops.append(("limit", value))
        return self

    def execute(self):
        self.client.queries.append((self.table_name, self.ops))
        if self.table_name in self.client.query_errors:
            raise self.client.query_errors[self.table_name]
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
        self.query_errors = {}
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

    def test_list_content_history_is_owner_scoped_and_bounded(self):
        owner = "00000000-0000-4000-8000-000000000001"
        self.client.query_data["content_history"] = [{
            "id": "history-1", "topic": "Topic", "script_hash": "abc",
        }]
        result = self.repo.list_content_history(owner, 900)
        self.assertEqual(result[0]["id"], "history-1")
        table, ops = self.client.queries[-1]
        self.assertEqual(table, "content_history")
        self.assertIn(("eq", "owner_user_id", owner), ops)
        self.assertIn(("order", "created_at", True), ops)
        self.assertIn(("limit", 500), ops)
        self.assertIn((
            "select",
            "id,job_id,category,topic,angle,script_text,script_hash,ig_caption,yt_title,yt_description,final_video_url,created_at",
        ), ops)

    def test_missing_owner_user_id_column_fails_permanently_without_fallback(self):
        class MissingOwnerColumnError(Exception):
            code = "42703"

        owner = "00000000-0000-4000-8000-000000000001"
        self.client.query_errors["content_history"] = MissingOwnerColumnError(
            "column content_history.owner_user_id does not exist"
        )
        with self.assertRaises(ContentHistoryOwnerScopeError) as caught:
            self.repo.list_content_history(owner)
        self.assertEqual(caught.exception.error_code, "content_history_owner_scope_unavailable")
        self.assertFalse(caught.exception.retryable)
        table, ops = self.client.queries[-1]
        self.assertEqual(table, "content_history")
        self.assertIn(("eq", "owner_user_id", owner), ops)
        self.assertEqual(len(self.client.queries), 1)

    def test_list_schedules_is_owner_scoped_and_returns_owner_for_worker_gate(self):
        owner = "00000000-0000-4000-8000-000000000001"
        self.client.query_data["studio_automation_schedules"] = [{
            "id": "schedule-1",
            "owner_user_id": owner,
            "target_key": "facebook_news_generate",
            "enabled": False,
            "execution_mode": "dry_run",
            "require_approval": True,
            "timezone": "Asia/Amman",
            "schedule_slots": [],
        }]
        result = self.repo.list_schedules(owner)
        self.assertEqual(result[0]["owner_user_id"], owner)
        _, ops = self.client.queries[-1]
        self.assertIn(("eq", "owner_user_id", owner), ops)
        self.assertIn((
            "select",
            "id,owner_user_id,target_key,enabled,execution_mode,approval_mode,require_approval,timezone,schedule_slots,next_run_at,last_run_at,last_run_status,last_error_code,last_job_id,updated_at",
        ), ops)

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

    def test_get_approval_is_owner_scoped(self):
        self.client.query_data["studio_approvals"] = [{"id": "approval-1", "status": "pending"}]
        result = self.repo.get_approval("owner-1", "approval-1")
        self.assertEqual(result["id"], "approval-1")
        _, ops = self.client.queries[-1]
        self.assertIn(("eq", "owner_user_id", "owner-1"), ops)
        self.assertIn(("eq", "id", "approval-1"), ops)

    def test_enqueue_scheduled_job_uses_single_owner_scoped_rpc(self):
        self.client.rpc_data["enqueue_scheduled_studio_job"] = {
            "status": "approved_jobs_ready",
            "job_ids": ["job-1", "job-2"],
        }
        result = self.repo.enqueue_scheduled_job(
            "schedule-1",
            "2026-12-19",
            "09:00",
            datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(result["status"], "approved_jobs_ready")
        name, args = self.client.rpcs[-1]
        self.assertEqual(name, "enqueue_scheduled_studio_job")
        self.assertEqual(args["p_schedule_id"], "schedule-1")
        self.assertEqual(args["p_run_date"], "2026-12-19")
        self.assertEqual(args["p_local_time"], "09:00")
        self.assertEqual(args["p_scheduled_for"], "2026-12-19T06:00:00+00:00")

    def test_meta_credentials_query_is_owner_scoped_and_only_meta(self):
        self.client.query_data["platform_connections"] = [
            {
                "platform": "facebook",
                "external_account_id": "1626432154290530",
                "connection_status": "connected",
                "access_token_ciphertext": "ciphertext-only",
            },
            {
                "platform": "instagram",
                "external_account_id": "17841400000000000",
                "connection_status": "connected",
                "access_token_ciphertext": "must-not-be-used",
            },
        ]
        result = self.repo.list_meta_credentials("owner-1", ("facebook", "instagram"))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["access_token_ciphertext"], "ciphertext-only")
        _, ops = self.client.queries[-1]
        self.assertIn(("eq", "owner_user_id", "owner-1"), ops)
        self.assertIn(("eq", "connection_status", "connected"), ops)
        self.assertIn(("in", "platform", ("facebook", "instagram")), ops)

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
        self.client.rpc_data["decide_studio_approval_with_schedule_mode"] = {"status": "rejected"}
        result = self.repo.decide_approval("owner-1", "approval-1", "rejected", None, "Not ready")
        self.assertEqual(result["status"], "rejected")
        name, args = self.client.rpcs[-1]
        self.assertEqual(name, "decide_studio_approval_with_schedule_mode")
        self.assertIsNone(args["p_preflight_checked_at"])

    def test_finish_publish_job_accepts_permanent_dry_run_failure(self):
        self.client.rpc_data["finish_studio_publish_job"] = {"value": True}
        self.assertTrue(self.repo.finish_publish_job(
            "owner-1", "job-1", 1, "failed_permanent",
            error_code="gemini_http_429",
        ))
        name, args = self.client.rpcs[-1]
        self.assertEqual(name, "finish_studio_publish_job")
        self.assertEqual(args["p_status"], "failed_permanent")
        self.assertEqual(args["p_error_code"], "gemini_http_429")

    def test_publish_job_limit_is_bounded_and_owner_is_selected(self):
        self.client.query_data["studio_publish_jobs"] = [{"id": "job-1", "max_attempts": 5, "locked_until": "2026-12-19T18:00:00+00:00", "publish_started_at": None}]
        rows = self.repo.list_publish_jobs("owner-1", 5000)
        self.assertEqual(rows[0]["max_attempts"], 5)
        self.assertEqual(rows[0]["locked_until"], "2026-12-19T18:00:00+00:00")
        self.assertIsNone(rows[0]["publish_started_at"])
        _, ops = self.client.queries[-1]
        self.assertIn(("select", "id,owner_user_id,group_id,platform,target_key,status,attempts,max_attempts,scheduled_for,created_at,updated_at,completed_at,error_code,platform_post_url,execution_mode,draft_id,approval_id,locked_until,publish_started_at"), ops)
        self.assertIn(("eq", "owner_user_id", "owner-1"), ops)
        self.assertIn(("limit", 500), ops)

    def test_schedule_save_uses_single_atomic_rpc(self):
        self.client.rpc_data["save_studio_automation_schedule"] = {"target_key": "facebook_news_generate", "enabled": False}
        result = self.repo.save_schedule({"p_owner_user_id": "owner-1", "p_target_key": "facebook_news_generate", "p_enabled": False})
        self.assertEqual(result["target_key"], "facebook_news_generate")
        self.assertEqual(self.client.rpcs[-1][0], "save_studio_automation_schedule")


if __name__ == "__main__":
    unittest.main()
