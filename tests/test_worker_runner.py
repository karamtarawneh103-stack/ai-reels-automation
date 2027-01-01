from __future__ import annotations

import contextlib
import io
import os
import socket
import sys
import unittest
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from control_api.studio_repository import InMemoryStudioRepository, SupabaseStudioRepository
from workers import runner
from workers.runner import (
    ERROR_CODE_PATTERN,
    WorkerSafetyError,
    check_gate,
    main,
    run_job,
    run_slot,
    run_targets_independently,
)


OWNER = "00000000-0000-4000-8000-000000000001"
JOB_ID = "b0e0e000-0000-4000-8000-000000000001"


def schedule_row(
    target,
    local_time,
    weekday,
    *,
    owner=OWNER,
    enabled=True,
    execution_mode="dry_run",
    require_approval=True,
):
    return {
        "id": f"schedule-{target}",
        "owner_user_id": owner,
        "target_key": target,
        "enabled": enabled,
        "execution_mode": execution_mode,
        "require_approval": require_approval,
        "timezone": "Asia/Amman",
        "schedule_slots": [{"local_time": local_time, "weekdays": [weekday]}],
    }


def claimed_job(**overrides):
    job = {
        "job_id": JOB_ID,
        "owner_user_id": OWNER,
        "platform": "facebook",
        "target_key": "facebook_news_generate",
        "payload": {"target_key": "facebook_news_generate", "execution_mode": "dry_run"},
        "execution_mode": "dry_run",
        "fencing_token": 1,
    }
    job.update(overrides)
    return job


class FakeRepository:
    def __init__(self, job=None, started=True, finish=True):
        self.job = job if job is not None else claimed_job()
        self.started = started
        self.finish = finish
        self.calls = []
        self.schedules = []

    def list_schedules(self, owner_user_id):
        self.calls.append(("list_schedules", owner_user_id))
        return [
            row for row in self.schedules
            if row.get("owner_user_id") == owner_user_id
        ]

    def reconcile_stale_publish_jobs(self, owner_user_id):
        self.calls.append(("reconcile", owner_user_id))
        return 0

    def claim_publish_job(self, owner_user_id, job_id):
        self.calls.append(("claim", owner_user_id, job_id))
        return self.job

    def mark_publish_job_started(self, owner_user_id, job_id, fencing_token):
        self.calls.append(("start", owner_user_id, job_id, fencing_token))
        return self.started

    def finish_publish_job(
        self, owner_user_id, job_id, fencing_token, status, *,
        error_code=None, platform_media_id=None, platform_post_url=None,
    ):
        self.calls.append((
            "finish", owner_user_id, job_id, fencing_token, status,
            error_code, platform_media_id, platform_post_url,
        ))
        return self.finish


class FakeQuery:
    def __init__(self, client, data):
        self.client = client
        self.data = data

    def select(self, value):
        self.client.table_select = value
        return self

    def eq(self, key, value):
        self.client.table_filters.append(("eq", key, value))
        return self

    def in_(self, key, value):
        self.client.table_filters.append(("in", key, value))
        return self

    def order(self, key, desc=False):
        self.client.table_filters.append(("order", key, desc))
        return self

    def limit(self, value):
        self.client.table_filters.append(("limit", value))
        return self

    def execute(self):
        return SimpleNamespace(data=self.data)


class FakeSupabaseClient:
    def __init__(self):
        self.rpc_calls = []
        self.table_filters = []
        self.table_select = None

    def rpc(self, name, args):
        self.rpc_calls.append((name, args))
        data = {
            "claim_studio_publish_job": [{
                "job_id": JOB_ID, "owner_user_id": OWNER, "target_key": "facebook_news_generate",
                "execution_mode": "dry_run", "fencing_token": 2,
            }],
            "mark_studio_publish_job_started": [True],
            "finish_studio_publish_job": [True],
            "reconcile_stale_studio_publish_jobs": [3],
            "enqueue_scheduled_studio_job": [{"status": "queued", "job_id": JOB_ID, "job_ids": [JOB_ID]}],
        }.get(name, [])
        return FakeQuery(self, data)

    def table(self, name):
        self.table_name = name
        if name == "studio_approvals":
            return FakeQuery(self, [{
                "id": "approval-1", "owner_user_id": OWNER, "draft_id": "draft-1",
                "status": "approved",
            }])
        return FakeQuery(self, [{
            "platform": "facebook", "external_account_id": "1626432154290530",
            "connection_status": "connected", "access_token_ciphertext": "opaque",
            "granted_scopes": ["pages_manage_posts"],
        }])


class WorkerRunnerTests(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def test_amman_timezone_falls_back_to_fixed_utc_plus_three(self):
        with patch.object(runner, "ZoneInfo", side_effect=ZoneInfoNotFoundError("tzdata unavailable")):
            actual = runner._resolve_amman_timezone()
        self.assertEqual(actual, timezone(timedelta(hours=3)))

    def test_empty_or_disabled_schedules_never_run_at_previous_proposal_times(self):
        for hour in (7, 9):
            now = datetime(2026, 12, 19, hour, 0, tzinfo=timezone(timedelta(hours=3)))
            for rows in (
                [],
                [schedule_row(
                    "facebook_news_generate", f"{hour:02d}:00", now.weekday(),
                    enabled=False,
                )],
            ):
                result = check_gate(
                    schedule_rows=rows,
                    owner_user_id=OWNER,
                    now=now,
                    automation_enabled=True,
                    ffmpeg_available=False,
                )
                self.assertFalse(result["needs_run"])
                self.assertFalse(result["needs_ffmpeg"])
                self.assertEqual(result["due_targets"], [])

    def test_custom_database_slot_is_the_only_due_slot(self):
        schedule = schedule_row("facebook_news_generate", "11:30", 5)
        due = check_gate(
            schedule_rows=[schedule],
            owner_user_id=OWNER,
            now=datetime(2026, 12, 19, 11, 30, tzinfo=timezone(timedelta(hours=3))),
            automation_enabled=True,
            ffmpeg_available=True,
        )
        self.assertTrue(due["needs_run"])
        self.assertEqual(due["due_targets"], ["facebook_news_generate"])
        for hour in (7, 9):
            not_due = check_gate(
                schedule_rows=[schedule],
                owner_user_id=OWNER,
                now=datetime(2026, 12, 19, hour, 0, tzinfo=timezone(timedelta(hours=3))),
                automation_enabled=True,
                ffmpeg_available=True,
            )
            self.assertFalse(not_due["needs_run"])
            self.assertEqual(not_due["due_targets"], [])

    def test_ffmpeg_is_required_only_for_due_instagram_generation(self):
        now = datetime(2026, 12, 19, 11, 30, tzinfo=timezone(timedelta(hours=3)))
        facebook = check_gate(
            schedule_rows=[schedule_row("facebook_news_generate", "11:30", now.weekday())],
            owner_user_id=OWNER,
            now=now,
            automation_enabled=True,
            ffmpeg_available=False,
        )
        instagram = check_gate(
            schedule_rows=[schedule_row("instagram_reels_generate", "11:30", now.weekday())],
            owner_user_id=OWNER,
            now=now,
            automation_enabled=True,
            ffmpeg_available=False,
        )
        self.assertFalse(facebook["needs_ffmpeg"])
        self.assertTrue(instagram["needs_ffmpeg"])

    def test_unsupported_targets_and_live_schedules_fail_closed(self):
        now = datetime(2026, 12, 19, 11, 30, tzinfo=timezone(timedelta(hours=3)))
        rows = [
            schedule_row("youtube_publish", "11:30", now.weekday()),
            schedule_row(
                "facebook_news_generate", "11:30", now.weekday(),
                execution_mode="live",
            ),
        ]
        result = check_gate(
            schedule_rows=rows,
            owner_user_id=OWNER,
            now=now,
            automation_enabled=True,
            ffmpeg_available=True,
        )
        self.assertFalse(result["needs_run"])
        self.assertEqual(result["due_targets"], [])
        live_gate = check_gate(
            schedule_rows=rows,
            owner_user_id=OWNER,
            now=now,
            automation_enabled=True,
            ffmpeg_available=True,
            execution_mode="live",
        )
        self.assertFalse(live_gate["needs_run"])
        self.assertEqual(live_gate["due_targets"], [])
        with self.assertRaisesRegex(Exception, "live_publish_targets_only"):
            run_slot(
                FakeRepository(), OWNER, "11:30", now.date(), now, {},
                execution_mode="live", allowed_owner_ids=(OWNER,), now=now,
                target_key="facebook_news_generate",
            )

    def test_check_gate_reports_owner_slot_and_ffmpeg_need(self):
        now = datetime(2026, 12, 19, 11, 30, tzinfo=timezone(timedelta(hours=3)))
        rows = [
            schedule_row("facebook_news_generate", "11:30", now.weekday()),
            schedule_row("instagram_reels_generate", "11:30", now.weekday()),
        ]
        result = check_gate(
            schedule_rows=rows,
            owner_user_id=OWNER,
            now=now,
            automation_enabled=True,
            ffmpeg_available=False,
        )
        self.assertTrue(result["needs_run"])
        self.assertTrue(result["needs_ffmpeg"])
        self.assertEqual(result["timezone"], "Asia/Amman")
        self.assertEqual(result["execution_mode"], "dry_run")
        self.assertEqual(set(result["due_targets"]), {
            "facebook_news_generate", "instagram_reels_generate"
        })

    def test_check_gate_blocks_instagram_when_ffprobe_is_missing(self):
        now = datetime(2026, 12, 19, 11, 30, tzinfo=timezone(timedelta(hours=3)))
        rows = [schedule_row("instagram_reels_generate", "11:30", now.weekday())]
        result = check_gate(
            schedule_rows=rows,
            owner_user_id=OWNER,
            now=now,
            automation_enabled=True,
            ffmpeg_available=True,
            ffprobe_available=False,
        )
        self.assertTrue(result["needs_run"])
        self.assertTrue(result["ffmpeg_available"])
        self.assertFalse(result["ffprobe_available"])
        self.assertTrue(result["needs_ffmpeg"])

    def test_check_gate_runs_a_slot_reached_late_but_not_after_the_catch_up_time(self):
        rows = [schedule_row("facebook_news_publish", "11:30", 5)]
        amman = timezone(timedelta(hours=3))

        def needs_run(hour, minute):
            return check_gate(
                schedule_rows=rows, owner_user_id=OWNER,
                now=datetime(2026, 12, 19, hour, minute, tzinfo=amman), slot="11:30",
                automation_enabled=True, ffmpeg_available=True,
            )["needs_run"]

        with patch.dict(os.environ, {"HT_STUDIO_CATCH_UP_MINUTES": ""}, clear=False):
            self.assertTrue(needs_run(11, 47))
            self.assertTrue(needs_run(11, 56))   # late scheduler delivery is caught up
            self.assertTrue(needs_run(17, 30))   # six hours is the ceiling
            self.assertFalse(needs_run(17, 31))
            self.assertTrue(needs_run(11, 5))    # jitter before the slot, as before
            self.assertFalse(needs_run(11, 4))
        with patch.dict(os.environ, {"HT_STUDIO_CATCH_UP_MINUTES": "25"}, clear=False):
            self.assertTrue(needs_run(11, 55))
            self.assertFalse(needs_run(11, 56))

    def test_check_gate_is_false_without_owner_schedule(self):
        now = datetime(2026, 12, 19, 8, 30, tzinfo=timezone(timedelta(hours=3)))
        result = check_gate(
            schedule_rows=[],
            owner_user_id=OWNER,
            now=now,
            automation_enabled=True,
            ffmpeg_available=False,
        )
        self.assertFalse(result["needs_run"])
        self.assertFalse(result["needs_ffmpeg"])
        self.assertEqual(result["due_targets"], [])

    def test_explicit_slot_override_cannot_bypass_current_time_gate(self):
        now = datetime(2026, 12, 19, 17, 45, tzinfo=timezone(timedelta(hours=3)))
        result = check_gate(
            schedule_rows=[schedule_row("facebook_news_publish", "11:30", 5)],
            owner_user_id=OWNER,
            now=now,
            slot="11:30",
            automation_enabled=True,
            ffmpeg_available=False,
        )
        self.assertEqual(result["due_targets"], [])
        self.assertFalse(result["needs_run"])
        self.assertFalse(result["needs_ffmpeg"])
        early = datetime(2026, 12, 19, 8, 30, tzinfo=timezone(timedelta(hours=3)))
        gen_result = check_gate(
            schedule_rows=[schedule_row("facebook_news_generate", "11:30", 5)],
            owner_user_id=OWNER,
            now=early,
            slot="11:30",
            automation_enabled=True,
            ffmpeg_available=False,
        )
        self.assertEqual(gen_result["due_targets"], [])
        self.assertFalse(gen_result["needs_run"])

    def test_naive_datetime_is_rejected(self):
        with self.assertRaisesRegex(Exception, "timezone_required"):
            check_gate(now=datetime(2026, 12, 19, 7, 0))

    def test_live_dispatch_cannot_run_a_dry_run_claimed_job(self):
        repo = FakeRepository()
        called = []
        with self.assertRaisesRegex(WorkerSafetyError, "live_execution_disabled"):
            run_job(
                repo,
                OWNER,
                JOB_ID,
                {"facebook_news_generate": lambda _job: called.append("handler")},
                execution_mode="live",
                allowed_owner_ids=(OWNER,),
            )
        self.assertEqual(called, [])
        self.assertEqual(repo.calls, [])

    def test_dry_run_job_uses_reconcile_claim_start_finish(self):
        repo = FakeRepository()
        seen = []
        def handler(job):
            seen.append(job["job_id"])
            return {"status": "dry_run_completed"}
        result = run_job(repo, OWNER, JOB_ID, {"facebook_news_generate": handler})
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(seen, [JOB_ID])
        self.assertEqual([call[0] for call in repo.calls], ["reconcile", "claim", "start", "finish"])
        self.assertEqual(repo.calls[-1][4], "dry_run_completed")

    def test_success_returns_only_allowlisted_artifact_metadata_for_next_workflow_stage(self):
        repo = FakeRepository(job=claimed_job(target_key="instagram_reels_generate", platform="instagram", payload={"target_key": "instagram_reels_generate", "execution_mode": "dry_run"}))
        result = run_job(
            repo,
            OWNER,
            JOB_ID,
            {"instagram_reels_generate": lambda _job: {
                "status": "dry_run_completed",
                "generated_count": 3,
                "draft_ids": ["draft-1", "draft-2", "draft-3"],
                "private_prompt": "must-not-leak",
                "artifacts": [{
                    "script_id": "ig-script-1",
                    "video_path": "C:/temp/reel.mp4",
                    "manifest_path": "C:/temp/manifest.json",
                    "attribution_path": "C:/temp/attribution.json",
                    "duration_sec": 28.5,
                    "width": 1080,
                    "height": 1920,
                    "video_codec": "h264",
                    "audio_codec": "aac",
                    "size_bytes": 123456,
                    "private_token": "must-not-leak",
                }],
            }},
        )
        summary = result["handler_result"]
        self.assertEqual(summary["generated_count"], 3)
        self.assertEqual(summary["draft_ids"], ["draft-1", "draft-2", "draft-3"])
        self.assertEqual(summary["artifacts"][0]["video_path"], "C:/temp/reel.mp4")
        self.assertNotIn("private_prompt", str(result))
        self.assertNotIn("private_token", str(result))

    def test_handler_exception_is_sanitized_and_retryable(self):
        repo = FakeRepository()
        def handler(_job):
            raise RuntimeError("access_token=TOP_SECRET")
        result = run_job(repo, OWNER, JOB_ID, {"facebook_news_generate": handler})
        self.assertEqual(result["status"], "failed_retryable")
        self.assertEqual(result["error_code"], "worker_handler_error")
        self.assertNotIn("TOP_SECRET", str(result))
        self.assertEqual(repo.calls[-1][4], "failed_retryable")
        self.assertEqual(repo.calls[-1][5], "worker_handler_error")

    def test_handler_cannot_return_remote_publish_identifiers(self):
        repo = FakeRepository()
        result = run_job(
            repo, OWNER, JOB_ID,
            {"facebook_news_generate": lambda _job: {
                "status": "dry_run_completed", "platform_post_url": "https://external.example/post"
            }},
        )
        self.assertEqual(result["status"], "failed_permanent")
        self.assertEqual(result["error_code"], "remote_result_blocked")
        self.assertEqual(repo.calls[-1][4], "failed_permanent")
        self.assertEqual(repo.calls[-1][5], "remote_result_blocked")

    def test_unavailable_handler_is_terminal(self):
        repo = FakeRepository()
        result = run_job(repo, OWNER, JOB_ID, {})
        self.assertEqual(result["status"], "failed_permanent")
        self.assertEqual(result["error_code"], "handler_unavailable")
        self.assertEqual(repo.calls[-1][4], "failed_permanent")
        self.assertEqual(repo.calls[-1][5], "handler_unavailable")

    def test_non_retryable_provider_error_is_terminal(self):
        class QuotaError(Exception):
            retryable = False
            error_code = "gemini_http_429"
        repo = FakeRepository()
        def handler(_job):
            raise QuotaError("quota details must not be logged")
        result = run_job(repo, OWNER, JOB_ID, {"facebook_news_generate": handler})
        self.assertEqual(result["status"], "failed_permanent")
        self.assertEqual(result["error_code"], "gemini_http_429")
        self.assertEqual(repo.calls[-1][4], "failed_permanent")

    def test_lost_lease_never_calls_handler_or_finish(self):
        repo = FakeRepository(started=False)
        called = []
        result = run_job(repo, OWNER, JOB_ID, {"facebook_news_generate": lambda job: called.append(job)})
        self.assertEqual(result["status"], "lease_lost")
        self.assertEqual(called, [])
        self.assertEqual([call[0] for call in repo.calls], ["reconcile", "claim", "start"])

    def test_finish_rejection_is_not_reported_as_persisted_failure(self):
        repo = FakeRepository(finish=False)
        result = run_job(repo, OWNER, JOB_ID, {"facebook_news_generate": lambda _job: {"status": "dry_run_completed"}})
        self.assertEqual(result["status"], "finish_rejected")

    def test_payload_target_mismatch_is_failed_closed(self):
        job = claimed_job(payload={"target_key": "instagram_reels_generate", "execution_mode": "dry_run"})
        repo = FakeRepository(job=job)
        result = run_job(repo, OWNER, JOB_ID, {"facebook_news_generate": lambda _job: {"status": "dry_run_completed"}})
        self.assertEqual(result["error_code"], "invalid_job_payload")
        self.assertEqual(repo.calls[-1][5], "invalid_job_payload")

    def test_claim_failure_is_sanitized(self):
        class BrokenRepository(FakeRepository):
            def claim_publish_job(self, owner_user_id, job_id):
                raise RuntimeError("service_role=secret")
        repo = BrokenRepository()
        result = run_job(repo, OWNER, JOB_ID, {})
        self.assertEqual(result["error_code"], "claim_failed")
        self.assertNotIn("secret", str(result))

    def test_invalid_owner_is_rejected(self):
        repo = FakeRepository()
        with self.assertRaisesRegex(Exception, "invalid_owner_id"):
            run_job(repo, "bad-owner", JOB_ID, {})
        self.assertEqual(repo.calls, [])

    def test_owner_must_be_in_configured_allowlist(self):
        repo = FakeRepository()
        with self.assertRaisesRegex(Exception, "owner_not_allowed"):
            run_job(repo, OWNER, JOB_ID, {}, allowed_owner_ids=("11111111-1111-4111-8111-111111111111",))
        self.assertEqual(repo.calls, [])

    def test_missing_owner_allowlist_fails_closed(self):
        repo = FakeRepository()
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(Exception, "owner_allowlist_missing"):
                run_job(repo, OWNER, JOB_ID, {})
        self.assertEqual(repo.calls, [])

    def test_dual_slot_targets_are_isolated(self):
        def process(target):
            if target == "facebook_news_generate":
                raise RuntimeError("token=must-not-appear")
            return "ok"
        results = run_targets_independently(
            "07:00", ["facebook_news_generate", "instagram_reels_generate"], process
        )
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["error_code"], "worker_handler_error")
        self.assertEqual(results[1]["status"], "completed")
        self.assertNotIn("must-not-appear", repr(results))

    def test_error_code_pattern_is_strict(self):
        self.assertTrue(ERROR_CODE_PATTERN.fullmatch("worker_error.v1:retry"))
        self.assertFalse(ERROR_CODE_PATTERN.fullmatch("TOKEN=secret"))

    def test_network_guard_proves_gate_and_isolation_are_offline(self):
        with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
            current = datetime(2026, 12, 19, 11, 30, tzinfo=timezone(timedelta(hours=3)))
            result = check_gate(
                schedule_rows=[schedule_row("facebook_news_generate", "11:30", current.weekday())],
                owner_user_id=OWNER,
                now=current,
                automation_enabled=True,
                ffmpeg_available=True,
            )
            isolated = run_targets_independently("11:30", ["facebook_news_generate"], lambda _x: "ok")
        self.assertTrue(result["needs_run"])
        self.assertEqual(isolated[0]["status"], "completed")

    def test_forbidden_provider_modules_are_not_imported(self):
        forbidden = ("agnes", "pixabay", "pexels", "youtube")
        loaded = [
            name for name in sys.modules
            if any(name.lower() == prefix or name.lower().startswith(prefix + ".") for prefix in forbidden)
        ]
        self.assertEqual(loaded, [])

    def test_cli_gate_is_read_only_and_live_flag_is_blocked(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--check-gate", "--slot", "07:00"])
        self.assertEqual(code, 0)
        self.assertIn('"execution_mode": "dry_run"', output.getvalue())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--execution-mode", "live"])
        self.assertEqual(code, 2)
        self.assertIn("live_mode_requires_manual_dispatch", output.getvalue())


class WorkerRepositoryAdapterTests(unittest.TestCase):
    def test_supabase_repository_uses_only_scoped_read_and_lifecycle_rpcs(self):
        client = FakeSupabaseClient()
        repo = SupabaseStudioRepository(client)
        rows = repo.list_meta_credentials(OWNER, ("facebook", "instagram"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(repo.get_meta_credentials(OWNER, ("facebook", "instagram")), rows)
        self.assertEqual(client.table_name, "platform_connections")
        self.assertIn(("eq", "owner_user_id", OWNER), client.table_filters)
        self.assertIn(("eq", "connection_status", "connected"), client.table_filters)

        approval = repo.get_approval(OWNER, "approval-1")
        self.assertEqual(approval["id"], "approval-1")
        self.assertEqual(client.table_name, "studio_approvals")

        job = repo.claim_publish_job(OWNER, JOB_ID)
        self.assertEqual(job["fencing_token"], 2)
        self.assertTrue(repo.mark_publish_job_started(OWNER, JOB_ID, 2))
        self.assertTrue(repo.finish_publish_job(OWNER, JOB_ID, 2, "dry_run_completed"))
        self.assertEqual(repo.reconcile_stale_publish_jobs(OWNER), 3)
        self.assertEqual(
            [name for name, _args in client.rpc_calls],
            [
                "claim_studio_publish_job",
                "mark_studio_publish_job_started",
                "finish_studio_publish_job",
                "reconcile_stale_studio_publish_jobs",
            ],
        )
        for _name, args in client.rpc_calls:
            self.assertEqual(args["p_owner_user_id"], OWNER)

    def test_supabase_repository_enqueues_through_the_durable_rpc(self):
        client = FakeSupabaseClient()
        repo = SupabaseStudioRepository(client)
        now = datetime(2026, 12, 19, 7, 0, tzinfo=ZoneInfo("Asia/Amman"))
        result = repo.enqueue_scheduled_job("schedule-id", now.date(), "07:00", now)
        self.assertEqual(result["status"], "queued")
        name, args = client.rpc_calls[0]
        self.assertEqual(name, "enqueue_scheduled_studio_job")
        self.assertEqual(args["p_schedule_id"], "schedule-id")
        self.assertEqual(args["p_local_time"], "07:00")

class InMemoryWorkerRepositoryTests(unittest.TestCase):
    def test_generation_slot_enqueue_claim_start_finish_is_dry_run_only(self):
        repo = InMemoryStudioRepository()
        now = datetime.now(ZoneInfo("Asia/Amman")).replace(second=0, microsecond=0)
        local_time = now.strftime("%H:%M")
        schedule = repo.save_schedule({
            "p_owner_user_id": OWNER,
            "p_target_key": "facebook_news_generate",
            "p_enabled": True,
            "p_execution_mode": "dry_run",
            "p_require_approval": True,
            "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{"local_time": local_time, "weekdays": [now.weekday()]}],
        })
        enqueued = repo.enqueue_scheduled_job(schedule["id"], now.date(), local_time, now)
        self.assertEqual(enqueued["status"], "queued")
        result = run_job(
            repo, OWNER, enqueued["job_id"],
            {"facebook_news_generate": lambda _job: {"status": "dry_run_completed"}},
            allowed_owner_ids=(OWNER,),
        )
        self.assertEqual(result["status"], "dry_run_completed")
        job = repo.list_publish_jobs(OWNER)[0]
        self.assertEqual(job["status"], "dry_run_completed")
        self.assertEqual(job["execution_mode"], "dry_run")

    def test_generation_enqueue_is_idempotent_for_the_same_slot(self):
        repo = InMemoryStudioRepository()
        now = datetime.now(ZoneInfo("Asia/Amman")).replace(second=0, microsecond=0)
        local_time = now.strftime("%H:%M")
        schedule = repo.save_schedule({
            "p_owner_user_id": OWNER,
            "p_target_key": "instagram_reels_generate",
            "p_enabled": True,
            "p_execution_mode": "dry_run",
            "p_require_approval": True,
            "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{"local_time": local_time, "weekdays": [now.weekday()]}],
        })
        first = repo.enqueue_scheduled_job(schedule["id"], now.date(), local_time, now)
        second = repo.enqueue_scheduled_job(schedule["id"], now.date(), local_time, now)
        self.assertEqual(first["job_id"], second["job_id"])
        self.assertEqual(len(repo.list_publish_jobs(OWNER)), 1)

    def test_publish_slot_never_creates_generic_job_without_approval(self):
        repo = InMemoryStudioRepository()
        now = datetime.now(ZoneInfo("Asia/Amman")).replace(second=0, microsecond=0)
        local_time = now.strftime("%H:%M")
        schedule = repo.save_schedule({
            "p_owner_user_id": OWNER,
            "p_target_key": "facebook_news_publish",
            "p_enabled": True,
            "p_execution_mode": "dry_run",
            "p_require_approval": True,
            "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{"local_time": local_time, "weekdays": [now.weekday()]}],
        })
        result = repo.enqueue_scheduled_job(schedule["id"], now.date(), local_time, now)
        self.assertEqual(result["status"], "skipped_waiting_approval")
        self.assertEqual(repo.list_publish_jobs(OWNER), [])

    def test_slot_run_isolates_facebook_failure_from_instagram_success(self):
        repo = InMemoryStudioRepository()
        fixed = datetime(2026, 12, 19, 7, 0, tzinfo=ZoneInfo("Asia/Amman"))
        with patch.object(repo, "_now", return_value=fixed.astimezone(timezone.utc)):
            facebook = repo.save_schedule({
                "p_owner_user_id": OWNER,
                "p_target_key": "facebook_news_generate",
                "p_enabled": True,
                "p_execution_mode": "dry_run",
                "p_require_approval": True,
                "p_timezone": "Asia/Amman",
                "p_schedule_slots": [{"local_time": "07:00", "weekdays": [fixed.weekday()]}],
            })
            instagram = repo.save_schedule({
                "p_owner_user_id": OWNER,
                "p_target_key": "instagram_reels_generate",
                "p_enabled": True,
                "p_execution_mode": "dry_run",
                "p_require_approval": True,
                "p_timezone": "Asia/Amman",
                "p_schedule_slots": [{"local_time": "07:00", "weekdays": [fixed.weekday()]}],
            })
            repo.save_schedule({
                "p_owner_user_id": OWNER,
                "p_target_key": "facebook_news_publish",
                "p_enabled": True,
                "p_execution_mode": "dry_run",
                "p_require_approval": True,
                "p_timezone": "Asia/Amman",
                "p_schedule_slots": [
                    {"local_time": "10:30", "weekdays": list(range(7))},
                    {"local_time": "13:45", "weekdays": list(range(7))},
                ],
            })
            repo.save_schedule({
                "p_owner_user_id": OWNER,
                "p_target_key": "instagram_reels_publish",
                "p_enabled": True,
                "p_execution_mode": "dry_run",
                "p_require_approval": True,
                "p_timezone": "Asia/Amman",
                "p_schedule_slots": [
                    {"local_time": "11:20", "weekdays": list(range(7))},
                    {"local_time": "14:45", "weekdays": list(range(7))},
                    {"local_time": "18:30", "weekdays": list(range(7))},
                ],
            })
            captured_handler_job = {}
            def facebook_handler(job):
                captured_handler_job.update(job)
                raise RuntimeError("access_token=do-not-leak")
            results = run_slot(
                repo, OWNER, "07:00", fixed.date(), fixed,
                {
                    "facebook_news_generate": facebook_handler,
                    "instagram_reels_generate": lambda _job: {"status": "dry_run_completed"},
                },
                allowed_owner_ids=(OWNER,),
                automation_enabled=True,
                now=fixed,
                ffmpeg_available=True,
            )
        by_target = {row["target_key"]: row for row in results}
        self.assertEqual(by_target["facebook_news_generate"]["status"], "failed_retryable")
        self.assertEqual(by_target["facebook_news_generate"]["error_code"], "worker_handler_error")
        self.assertEqual(by_target["instagram_reels_generate"]["status"], "dry_run_completed")
        self.assertNotIn("do-not-leak", repr(results))
        passed_schedule_targets = {
            row["target_key"] for row in captured_handler_job["_schedule_rows"]
        }
        self.assertTrue({
            "facebook_news_publish",
            "instagram_reels_publish",
        }.issubset(passed_schedule_targets))

    def test_slot_run_never_reads_or_enqueues_another_owners_schedule(self):
        repo = InMemoryStudioRepository()
        owner_b = "11111111-1111-4111-8111-111111111111"
        fixed = datetime(2026, 12, 19, 7, 0, tzinfo=ZoneInfo("Asia/Amman"))
        with patch.object(repo, "_now", return_value=fixed.astimezone(timezone.utc)):
            repo.save_schedule({
                "p_owner_user_id": owner_b,
                "p_target_key": "facebook_news_generate",
                "p_enabled": True,
                "p_execution_mode": "dry_run",
                "p_require_approval": True,
                "p_timezone": "Asia/Amman",
                "p_schedule_slots": [{"local_time": "07:00", "weekdays": [fixed.weekday()]}],
            })
            results = run_slot(
                repo, OWNER, "07:00", fixed.date(), fixed,
                {"facebook_news_generate": lambda _job: {"status": "dry_run_completed"}},
                allowed_owner_ids=(OWNER,),
                automation_enabled=True,
                now=fixed,
                ffmpeg_available=True,
            )
        self.assertEqual(results[0]["status"], "no_op")
        self.assertEqual(results[0]["reason"], "schedule_not_due")
        self.assertEqual(repo.list_publish_jobs(owner_b), [])

    def test_slot_run_is_noop_without_wave3b_or_3c_handlers(self):
        repo = FakeRepository()
        result = run_slot(
            repo, OWNER, "09:00", "2026-12-19", "2026-12-19T09:00:00+03:00", {},
            allowed_owner_ids=(OWNER,),
        )
        self.assertEqual(result[0]["status"], "no_op")
        self.assertEqual(repo.calls, [])

    def test_failed_permanent_jobs_cannot_be_claimed_again(self):
        repo = InMemoryStudioRepository()
        fixed = datetime(2026, 12, 19, 7, 0, tzinfo=ZoneInfo("Asia/Amman"))
        with patch.object(repo, "_now", return_value=fixed.astimezone(timezone.utc)):
            schedule = repo.save_schedule({
                "p_owner_user_id": OWNER,
                "p_target_key": "facebook_news_generate",
                "p_enabled": True,
                "p_execution_mode": "dry_run",
                "p_require_approval": True,
                "p_timezone": "Asia/Amman",
                "p_schedule_slots": [{"local_time": "07:00", "weekdays": [fixed.weekday()]}],
            })
            job_id = repo.enqueue_scheduled_job(
                schedule["id"], fixed.date(), "07:00", fixed
            )["job_id"]
            claimed = repo.claim_publish_job(OWNER, job_id)
            self.assertTrue(repo.mark_publish_job_started(
                OWNER, job_id, claimed["fencing_token"]
            ))
            self.assertTrue(repo.finish_publish_job(
                OWNER, job_id, claimed["fencing_token"],
                "failed_permanent", error_code="gemini_http_429",
            ))
            self.assertIsNone(repo.claim_publish_job(OWNER, job_id))

    def test_inmemory_repository_owner_isolation_covers_claim_finish_and_reconcile(self):
        repo = InMemoryStudioRepository()
        owner_b = "11111111-1111-4111-8111-111111111111"
        fixed = datetime(2026, 12, 19, 7, 0, tzinfo=ZoneInfo("Asia/Amman"))
        with patch.object(repo, "_now", return_value=fixed.astimezone(timezone.utc)):
            def make_job(owner, target="facebook_news_generate"):
                schedule = repo.save_schedule({
                    "p_owner_user_id": owner,
                    "p_target_key": target,
                    "p_enabled": True,
                    "p_execution_mode": "dry_run",
                    "p_require_approval": True,
                    "p_timezone": "Asia/Amman",
                    "p_schedule_slots": [{"local_time": "07:00", "weekdays": [fixed.weekday()]}],
                })
                return repo.enqueue_scheduled_job(
                    schedule["id"], fixed.date(), "07:00", fixed
                )["job_id"]
            job_a = make_job(OWNER)
            job_b = make_job(owner_b)
            live_job = make_job(OWNER, "instagram_reels_generate")
            live_row = next(row for row in repo._jobs if row["id"] == live_job)
            live_row.update(
                execution_mode="live",
                status="publishing",
                locked_until=(fixed.astimezone(timezone.utc) - timedelta(minutes=1)).isoformat(),
            )
            self.assertIsNone(repo.claim_publish_job(owner_b, job_a))
            claimed_a = repo.claim_publish_job(OWNER, job_a)
            self.assertTrue(repo.mark_publish_job_started(OWNER, job_a, claimed_a["fencing_token"]))
            self.assertFalse(repo.finish_publish_job(owner_b, job_a, claimed_a["fencing_token"], "dry_run_completed"))
            claimed_b = repo.claim_publish_job(owner_b, job_b)
            self.assertTrue(repo.mark_publish_job_started(owner_b, job_b, claimed_b["fencing_token"]))
            for job in repo._jobs:
                if job["id"] in {job_a, job_b}:
                    job["locked_until"] = (
                        fixed.astimezone(timezone.utc) - timedelta(minutes=1)
                    ).isoformat()
            self.assertEqual(repo.reconcile_stale_publish_jobs(OWNER), 2)
            states = {
                job["id"]: job["status"]
                for job in repo._jobs
                if job["id"] in {job_a, job_b, live_job}
            }
        self.assertEqual(states[job_a], "failed_retryable")
        self.assertEqual(states[live_job], "uncertain")
        self.assertEqual(states[job_b], "publishing")
        self.assertIsNone(repo.claim_publish_job(OWNER, live_job))

    def test_inmemory_list_drafts_is_owner_scoped_and_returns_only_draft_status(self):
        repo = InMemoryStudioRepository()
        repo._drafts[(OWNER, "draft")] = {
            "id": "draft", "owner_user_id": OWNER, "status": "draft",
            "updated_at": "2026-12-19T08:00:00+03:00",
        }
        repo._drafts[(OWNER, "approved")] = {
            "id": "approved", "owner_user_id": OWNER, "status": "approved",
            "updated_at": "2026-12-19T09:00:00+03:00",
        }
        repo._drafts[(OWNER, "archived")] = {
            "id": "archived", "owner_user_id": OWNER, "status": "archived",
            "updated_at": "2026-12-19T10:00:00+03:00",
        }
        repo._drafts[("11111111-1111-4111-8111-111111111111", "other")] = {
            "id": "other", "owner_user_id": "11111111-1111-4111-8111-111111111111",
            "status": "draft", "updated_at": "2026-12-19T11:00:00+03:00",
        }
        rows = repo.list_drafts(OWNER)
        self.assertEqual([row["id"] for row in rows], ["draft"])

    def test_inmemory_content_history_excludes_legacy_null_and_other_owners(self):
        repo = InMemoryStudioRepository()
        repo._content_history = [
            {"owner_user_id": OWNER, "id": "old", "created_at": "2026-12-18T00:00:00+00:00"},
            {"owner_user_id": OWNER, "id": "new", "created_at": "2026-12-19T00:00:00+00:00"},
            {"owner_user_id": None, "id": "legacy", "created_at": "2026-12-17T00:00:00+00:00"},
            {"owner_user_id": "11111111-1111-4111-8111-111111111111", "id": "other", "created_at": "2026-12-20T00:00:00+00:00"},
        ]
        rows = repo.list_content_history(OWNER, limit=10)
        self.assertEqual([row["id"] for row in rows], ["new", "old"])

    def test_inmemory_repository_has_no_credentials(self):
        repo = InMemoryStudioRepository()
        self.assertEqual(repo.list_meta_credentials(OWNER, ("facebook", "instagram")), [])
        self.assertEqual(repo.get_meta_credentials(OWNER, ("facebook", "instagram")), [])

    def test_repository_rejects_live_finish_and_untrusted_error_codes(self):
        client = FakeSupabaseClient()
        repo = SupabaseStudioRepository(client)
        with self.assertRaises(ValueError):
            repo.finish_publish_job(OWNER, JOB_ID, 1, "published")
        with self.assertRaises(ValueError):
            repo.finish_publish_job(OWNER, JOB_ID, 1, "failed_retryable", error_code="TOKEN=secret")
        self.assertEqual(client.rpc_calls, [])


if __name__ == "__main__":
    unittest.main()
