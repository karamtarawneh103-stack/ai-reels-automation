from pathlib import Path
import unittest


MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "supabase"
    / "migrations"
    / "20261219000100_studio_durable_workflow.sql"
)


class DurableWorkflowApprovalGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = MIGRATION.read_text(encoding="utf-8").lower()

    def function_body(self, name):
        start = self.sql.index(f"create or replace function public.{name}")
        end = self.sql.index("$function$;", start)
        return self.sql[start:end]

    def test_jobs_are_created_only_after_explicit_approval(self):
        create_body = self.function_body("create_studio_approval")
        decide_body = self.function_body("decide_studio_approval")
        self.assertNotIn("insert into public.studio_publish_jobs", create_body)
        self.assertIn("if v_new_status = 'approved' then", decide_body)
        self.assertIn("insert into public.studio_publish_jobs", decide_body)
        self.assertIn("publish_job_queued_for_approval", decide_body)
        self.assertIn("pg_catalog.md5('studio-approval-publish|'", decide_body)

    def test_publish_job_has_immutable_platform_snapshot(self):
        decide_body = self.function_body("decide_studio_approval")
        for key in (
            "'schema_version', 1",
            "'snapshot_source', 'studio_approval'",
            "'approval_id', v_approval.id",
            "'draft_id', v_approval.draft_id",
            "'target_key', v_target_key",
            "'platform', v_platform",
            "'execution_mode', 'dry_run'",
            "'payload_fingerprint', v_approval.payload_fingerprint",
            "'preflight_idempotency_key', v_approval.preflight_idempotency_key",
            "'scheduled_for', v_approval.scheduled_for",
            "'media_asset_id', v_draft.media_asset_id",
            "'draft_snapshot', v_draft.payload",
        ):
            self.assertIn(key, decide_body)
        self.assertIn("studio_publish_jobs_approval_binding_required", self.sql)
        self.assertIn("payload -> 'draft_snapshot'", self.sql)
        self.assertIn("payload ->> 'preflight_idempotency_key'", self.sql)

    def test_claim_is_owner_scoped_and_requires_current_approved_snapshot(self):
        body = self.function_body("claim_studio_publish_job")
        for fragment in (
            "job.owner_user_id = p_owner_user_id",
            "approval.owner_user_id = p_owner_user_id",
            "approval.status = 'approved'",
            "draft.status = 'draft'",
            "draft.archived_at is null",
            "draft.payload_fingerprint = approval.payload_fingerprint",
            "job.payload_fingerprint = approval.payload_fingerprint",
            "job.payload -> 'draft_snapshot' = draft.payload",
            "approval.target_platforms @> array[job.platform]::text[]",
            "for update of job skip locked",
        ):
            self.assertIn(fragment, body)

    def test_mark_started_revalidates_fingerprint_and_snapshot(self):
        body = self.function_body("mark_studio_publish_job_started")
        self.assertIn("v_approval.status <> 'approved'", body)
        self.assertIn("v_draft.archived_at is not null", body)
        self.assertIn("v_job.payload -> 'draft_snapshot' <> v_draft.payload", body)
        self.assertIn("v_job.payload ->> 'preflight_idempotency_key' <> v_approval.preflight_idempotency_key", body)
        self.assertIn("job.fencing_token = p_fencing_token", body)

    def test_publish_schedule_returns_approved_job_ids_without_inserting(self):
        body = self.function_body("enqueue_scheduled_studio_job")
        start = body.index("if v_schedule.target_key in ('facebook_news_publish', 'instagram_reels_publish')")
        end = body.index("-- generation targets still create one idempotent queue row per schedule slot.", start)
        publish_branch = body[start:end]
        self.assertNotIn("insert into public.studio_publish_jobs", publish_branch)
        self.assertIn("'skipped_waiting_approval'", publish_branch)
        self.assertIn("'approved_jobs_ready'", publish_branch)
        self.assertIn("'job_ids'", publish_branch)
        self.assertIn("approval.status = 'approved'", publish_branch)
        self.assertIn("draft.payload_fingerprint = approval.payload_fingerprint", publish_branch)

    def test_multi_platform_approval_completes_only_after_all_jobs(self):
        body = self.function_body("finish_studio_publish_job")
        self.assertIn("v_final_status in ('dry_run_completed', 'completed')", body)
        self.assertIn("pending_job.status not in ('dry_run_completed', 'completed')", body)
        self.assertIn("set status = case", body)

    def test_manual_dry_run_cancels_non_running_jobs(self):
        body = self.function_body("complete_studio_dry_run")
        self.assertIn("job.status in ('publishing', 'uncertain')", body)
        self.assertIn("status in ('queued', 'preparing', 'failed_retryable')", body)
        self.assertIn("error_code = 'completed_via_manual_dry_run'", body)
        self.assertIn("'publish_jobs_cancelled'", body)

    def test_all_cancellation_paths_include_failed_retryable(self):
        self.assertEqual(self.sql.count("status in ('queued', 'preparing', 'failed_retryable')"), 6)

    def test_youtube_is_excluded_from_this_durable_publishing_phase(self):
        body = self.function_body("decide_studio_approval")
        self.assertIn("'youtube' = any(v_approval.target_platforms)", body)
        self.assertIn("youtube approvals are outside", body)

    def test_scheduler_does_not_add_pg_cron_or_pg_net(self):
        self.assertNotIn("create extension pg_cron", self.sql)
        self.assertNotIn("create extension pg_net", self.sql)
        self.assertNotIn("net.http_post", self.sql)


if __name__ == "__main__":
    unittest.main()
