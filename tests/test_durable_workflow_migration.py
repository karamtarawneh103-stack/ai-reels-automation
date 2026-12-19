from __future__ import annotations

import re
import unittest
from pathlib import Path

MIGRATION = Path(__file__).parents[1] / "supabase" / "migrations" / "20261219000100_studio_durable_workflow.sql"


class DurableWorkflowMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = MIGRATION.read_text(encoding="utf-8").lower()

    def test_migration_is_additive_and_transactional(self):
        self.assertTrue(self.sql.lstrip().startswith("--"))
        self.assertIn("begin;", self.sql)
        self.assertTrue(self.sql.rstrip().endswith("commit;"))
        self.assertNotRegex(self.sql, r"\bdrop\s+(table|column|schema|extension)\b")
        self.assertNotRegex(self.sql, r"\btruncate\s+table\b")

    def test_scheduler_is_db_gated_without_pg_cron_or_pg_net(self):
        self.assertNotIn("pg_cron", self.sql)
        self.assertNotIn("pg_net", self.sql)
        self.assertNotIn("cron_job_ids", self.sql)
        self.assertNotIn("cron_expressions_utc", self.sql)
        self.assertIn("create table public.studio_automation_schedules", self.sql)
        self.assertIn("enabled boolean not null default false", self.sql)
        self.assertIn("execution_mode text not null default 'dry_run'", self.sql)
        self.assertIn("require_approval boolean not null default true", self.sql)
        for target in ("facebook_news_generate", "facebook_news_publish", "instagram_reels_generate", "instagram_reels_publish"):
            self.assertIn(target, self.sql)
        self.assertIn("create or replace function public.save_studio_automation_schedule", self.sql)
        self.assertIn("create or replace function public.enqueue_scheduled_studio_job", self.sql)
        self.assertIn("outside_dispatch_window", self.sql)

    def test_draft_ids_support_text_fallback_and_protect_media(self):
        self.assertRegex(self.sql, r"create table public\.studio_drafts\s*\(\s*id text primary key")
        self.assertIn("media_asset_id uuid null references public.studio_media_assets(id) on delete restrict", self.sql)
        self.assertIn("status in ('draft', 'archived')", self.sql)
        self.assertIn("studio_drafts_media_asset_id_idx", self.sql)
        self.assertIn("studio_publish_jobs_media_asset_id_idx", self.sql)

    def test_approvals_are_separate_and_one_active_per_draft(self):
        self.assertIn("create table public.studio_approvals", self.sql)
        self.assertIn("on public.studio_approvals(owner_user_id, draft_id)", self.sql)
        self.assertIn("where status in ('pending', 'approved')", self.sql)
        self.assertIn("unique (owner_user_id, idempotency_key)", self.sql)
        self.assertIn("preflight_idempotency_key text not null", self.sql)
        self.assertIn("studio_approvals_preflight_idempotency_valid", self.sql)
        self.assertIn("public.complete_studio_dry_run(uuid, uuid, text)", self.sql)
        self.assertIn("'dry_run_completed'", self.sql)
        self.assertIn("'completed'", self.sql)

    def test_event_log_is_append_only_without_parent_fk(self):
        self.assertIn("create table public.studio_workflow_events", self.sql)
        self.assertIn("revoke update, delete, truncate, references, trigger on table public.studio_workflow_events", self.sql)
        self.assertNotRegex(self.sql, r"studio_workflow_events[\s\S]{0,1200}references public\.studio_(drafts|approvals|publish_jobs)")
        self.assertIn("grant select on table public.studio_workflow_events to service_role", self.sql)

    def test_publish_jobs_reuse_locked_until_and_add_fencing(self):
        self.assertIn("add column scheduled_for timestamptz", self.sql)
        self.assertIn("add column draft_id text", self.sql)
        self.assertIn("add column approval_id uuid", self.sql)
        self.assertIn("add column fencing_token bigint not null default 0", self.sql)
        self.assertNotIn("add column lease_until", self.sql)
        self.assertIn("locked_until = pg_catalog.now() + interval '10 minutes'", self.sql)
        self.assertIn("for update of job skip locked", self.sql)
        self.assertIn("get diagnostics v_rows = row_count", self.sql)
        self.assertIn("reconcile_stale_studio_publish_jobs(p_owner_user_id uuid)", self.sql)
        self.assertIn("public.claim_studio_publish_job(uuid, uuid)", self.sql)
        self.assertIn("public.mark_studio_publish_job_started(uuid, uuid, bigint)", self.sql)
        self.assertIn("public.finish_studio_publish_job(uuid, uuid, bigint, text, text, text, text)", self.sql)
        self.assertIn("add column max_attempts integer not null default 3", self.sql)
        self.assertIn("add column payload_fingerprint text null", self.sql)
        self.assertIn("check (max_attempts between 1 and 10)", self.sql)
        self.assertIn("studio_publish_jobs_approval_binding_required", self.sql)
        self.assertIn("'dry_run_completed'", self.sql)
        self.assertIn("'skipped_waiting_approval'", self.sql)
        self.assertIn("'cancelled'", self.sql)

    def test_draft_mutations_cancel_non_running_jobs(self):
        self.assertIn("error_code = 'draft_revision_changed'", self.sql)
        self.assertIn("error_code = 'draft_archived'", self.sql)
        self.assertGreaterEqual(self.sql.count("status in ('queued', 'preparing', 'failed_retryable')"), 6)

    def test_idempotency_conflict_target_matches_existing_unique_index(self):
        self.assertIn("on conflict (owner_user_id, idempotency_key, platform) do nothing", self.sql)
        self.assertNotIn("on conflict (idempotency_key)", self.sql)
        self.assertIn("v_idempotency_key := pg_catalog.md5(v_schedule.target_key || '|' || v_slot_key)", self.sql)

    def test_approval_lock_order_is_draft_then_approval(self):
        for function_name in ("complete_studio_dry_run", "create_studio_approval", "decide_studio_approval"):
            start = self.sql.index("create or replace function public." + function_name)
            end = self.sql.index("$function$;", start)
            body = self.sql[start:end]
            draft_lock = body.index("from public.studio_drafts")
            draft_for_update = body.index("for update", draft_lock)
            approval_lock = body.index("from public.studio_approvals", draft_for_update)
            approval_for_update = body.index("for update", approval_lock)
            self.assertLess(draft_for_update, approval_lock)
            self.assertLess(approval_lock, approval_for_update)

        archive_start = self.sql.index("create or replace function public.archive_studio_draft")
        archive_end = self.sql.index("$function$;", archive_start)
        archive_body = self.sql[archive_start:archive_end]
        draft_update = archive_body.index("update public.studio_drafts")
        approval_update = archive_body.index("update public.studio_approvals", draft_update)
        self.assertLess(draft_update, approval_update)
    def test_live_execution_fails_closed(self):
        self.assertIn("p_execution_mode <> 'dry_run'", self.sql)
        self.assertIn("job.execution_mode = 'dry_run'", self.sql)
        self.assertIn("job.execution_mode = 'dry_run'", self.sql)
        self.assertIn("set status = 'publishing'", self.sql)
        self.assertIn("job.status = 'preparing'", self.sql)

    def test_retryable_jobs_have_bounded_backoff_and_owner_scoped_fencing(self):
        self.assertIn("job.owner_user_id = p_owner_user_id", self.sql)
        self.assertIn("job.status in ('queued', 'failed_retryable')", self.sql)
        self.assertIn("job.attempts < job.max_attempts", self.sql)
        self.assertIn("pg_catalog.power(2::numeric", self.sql)
        self.assertIn("status = 'uncertain'", self.sql)
        self.assertIn("job.execution_mode = 'live'", self.sql)
        self.assertIn("p_error_code !~ '^[a-z0-9_.:-]{1,64}$'", self.sql)
        self.assertIn("stale_fencing_token_or_invalid_state", self.sql)

    def test_approval_idempotency_is_rechecked_after_draft_lock(self):
        start = self.sql.index("create or replace function public.create_studio_approval")
        end = self.sql.index("$function$;", start)
        body = self.sql[start:end]
        draft_lock = body.index("from public.studio_drafts")
        recheck = body.index("idempotency_key = p_idempotency_key", draft_lock)
        active_approval_lock = body.index("from public.studio_approvals", recheck)
        self.assertLess(draft_lock, recheck)
        self.assertLess(recheck, active_approval_lock)
        self.assertIn("on conflict (owner_user_id, idempotency_key) do nothing", body)

    def test_all_security_definer_functions_are_owned_by_postgres(self):
        functions = re.findall(r"create or replace function public\.([a-z0-9_]+)\([\s\S]*?\$function\$;", self.sql)
        owners = set(re.findall(r"alter function public\.([a-z0-9_]+)\(", self.sql))
        self.assertTrue(functions)
        self.assertEqual(set(functions), owners)

    def test_security_definer_functions_lock_search_path_and_owner(self):
        functions = re.findall(r"create or replace function public\.[\s\S]*?\$function\$;", self.sql)
        self.assertGreaterEqual(len(functions), 10)
        for function in functions:
            self.assertIn("security definer", function)
            self.assertIn("set search_path = pg_catalog", function)
        self.assertIn("owner to postgres", self.sql)


if __name__ == "__main__":
    unittest.main()
