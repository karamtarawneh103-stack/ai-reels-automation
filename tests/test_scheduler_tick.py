"""The database wakes the platform for a due publish slot; a tick is accepted once and run once."""
from __future__ import annotations

import os
import re
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_automation_workflow import handler_factory, make_approved_facebook_repo  # noqa: E402

from control_api import main as api  # noqa: E402
from control_api import scheduler_tick  # noqa: E402
from control_api.studio_repository import (  # noqa: E402
    SCHEDULER_TICK_MAX_AGE_SECONDS,
    SCHEDULER_TICK_OUTCOMES,
    InMemoryStudioRepository,
)
from workers import runner  # noqa: E402

OWNER = "00000000-0000-4000-8000-000000000001"
AMMAN = ZoneInfo("Asia/Amman")
EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]
MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "supabase" / "migrations" / "20261224000100_studio_scheduler_ticks.sql"
)
ROUTE = "/api/v1/internal/scheduler/tick"


class PublishSlotRunTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER, "HT_STUDIO_CATCH_UP_MINUTES": ""}, clear=False)
        env.start()
        self.addCleanup(env.stop)

    def test_a_due_publish_slot_runs_once_without_the_github_event(self):
        late = datetime(2026, 12, 19, 13, 40, tzinfo=AMMAN)   # the slot was 11:30
        repo, _approval, _scheduled = make_approved_facebook_repo(run_time=late)
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": ""}):
            summary = runner.run_scheduled_publish_slots(repo, now=late, handlers_factory=handler_factory)
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["execution_mode"], "scheduled")
        self.assertEqual(repo._jobs[0]["status"], "dry_run_completed")
        self.assertEqual([item["target_key"] for item in summary["results"]], ["facebook_news_publish"])
        self.assertTrue(set().union(*summary["results"]) <= {"target_key", "status", "reason", "error_code", "job_id"})

        again = late + timedelta(minutes=5)
        repo._now = lambda: again.astimezone(timezone.utc)
        with patch.object(repo, "enqueue_scheduled_job", side_effect=AssertionError("slot handled twice")):
            summary = runner.run_scheduled_publish_slots(repo, now=again, handlers_factory=handler_factory)
        self.assertEqual((summary["status"], summary["results"]), ("no_op", []))
        self.assertEqual(len(repo._jobs), 1)

    def test_generation_slots_are_left_to_the_scheduled_workflow(self):
        repo = InMemoryStudioRepository()
        repo.save_schedule({
            "p_owner_user_id": OWNER, "p_target_key": "instagram_reels_generate", "p_enabled": True,
            "p_execution_mode": "dry_run", "p_require_approval": True, "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{"local_time": "11:30", "weekdays": EVERY_DAY}],
        })
        now = datetime(2026, 12, 19, 11, 31, tzinfo=AMMAN)
        self.assertTrue(runner.check_due_gate(repo, OWNER, now=now, execution_mode="scheduled")["needs_run"])
        builder = unittest.mock.Mock(side_effect=AssertionError("no handlers for generation"))
        summary = runner.run_scheduled_publish_slots(repo, now=now, handlers_factory=builder)
        self.assertEqual((summary["status"], summary["results"]), ("no_op", []))
        builder.assert_not_called()

    def test_owners_come_from_the_allowlist_and_a_missing_one_blocks_the_run(self):
        with patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": ""}):
            with self.assertRaises(runner.WorkerSafetyError) as raised:
                runner.run_scheduled_publish_slots(InMemoryStudioRepository())
        self.assertEqual(raised.exception.error_code, "owner_allowlist_missing")
        with self.assertRaises(runner.WorkerSafetyError):
            runner.run_scheduled_publish_slots(InMemoryStudioRepository(), now=datetime(2026, 12, 19, 11, 31))

    def test_overall_status_matches_the_command_line_roll_up(self):
        self.assertEqual(runner.overall_status([{"status": "skipped_waiting_approval"}]), "no_op")
        self.assertEqual(runner.overall_status([{"status": "completed"}, {"status": "no_op"}]), "completed")
        self.assertEqual(runner.overall_status([{"status": "completed"}, {"status": "uncertain"}]), "failed")
        self.assertEqual(runner.overall_status([]), "completed")


class TickStoreTests(unittest.TestCase):
    def test_a_tick_is_accepted_once_and_only_while_fresh(self):
        repo = InMemoryStudioRepository()
        start = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)
        repo._now = lambda: start
        fresh, stale = repo.issue_scheduler_tick(), repo.issue_scheduler_tick()
        self.assertFalse(repo.finish_scheduler_tick(fresh, "no_op", {}))          # not accepted yet
        self.assertTrue(repo.consume_scheduler_tick(fresh))
        self.assertFalse(repo.consume_scheduler_tick(fresh))
        self.assertFalse(repo.consume_scheduler_tick("11111111-1111-4111-8111-111111111111"))
        repo._now = lambda: start + timedelta(seconds=SCHEDULER_TICK_MAX_AGE_SECONDS + 1)
        self.assertFalse(repo.consume_scheduler_tick(stale))
        self.assertTrue(repo.finish_scheduler_tick(fresh, "completed", {"results": []}))
        self.assertFalse(repo.finish_scheduler_tick(fresh, "failed", {}))          # closed once
        with self.assertRaises(ValueError):
            repo.finish_scheduler_tick(fresh, "published", {})


class TickRunTests(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryStudioRepository()
        self.tick = self.repo.issue_scheduler_tick()
        self.repo.consume_scheduler_tick(self.tick)

    def _run(self, run):
        self.assertTrue(scheduler_tick.try_begin_run())
        outcome = scheduler_tick.run_accepted_tick(self.repo, self.tick, run=run)
        self.assertTrue(scheduler_tick.try_begin_run(), "the run reservation was not released")
        scheduler_tick._run_lock.release()
        return outcome, self.repo._scheduler_ticks[self.tick]

    def test_the_outcome_and_results_are_recorded_on_the_tick(self):
        results = [{"target_key": "facebook_news_publish", "status": "completed"}]
        outcome, tick = self._run(lambda _repo: {"status": "completed", "local_time": "t", "results": results})
        self.assertEqual((outcome, tick["outcome"]), ("completed", "completed"))
        self.assertEqual(tick["detail"], {"local_time": "t", "results": results})

    def test_a_safety_stop_is_recorded_as_blocked_with_its_code(self):
        def blocked(_repo):
            raise runner.WorkerSafetyError("owner_allowlist_missing")
        outcome, tick = self._run(blocked)
        self.assertEqual((outcome, tick["detail"]), ("blocked", {"error_code": "owner_allowlist_missing"}))

    def test_a_crash_or_an_unknown_status_is_recorded_as_failed_without_details(self):
        def crash(_repo):
            raise RuntimeError("token=secret-value")
        with self.assertLogs("control_api.scheduler_tick", level="ERROR") as logs:
            outcome, tick = self._run(crash)
        self.assertEqual((outcome, tick["detail"]), ("failed", {"error_code": "worker_runtime_failed"}))
        self.assertNotIn("secret-value", "\n".join(logs.output))
        tick.update(finished_at=None, outcome=None)
        outcome, _tick = self._run(lambda _repo: {"status": "published", "results": "x"})
        self.assertEqual(outcome, "failed")

    def test_a_failure_to_record_the_outcome_still_releases_the_run(self):
        with patch.object(self.repo, "finish_scheduler_tick", side_effect=RuntimeError("down")):
            with self.assertLogs("control_api.scheduler_tick", level="ERROR"):
                outcome, _tick = self._run(lambda _repo: {"status": "no_op", "results": []})
        self.assertEqual(outcome, "no_op")

    def test_tick_ids_and_the_attempt_limit(self):
        self.assertEqual(scheduler_tick.parse_tick_id({"tick_id": self.tick.upper()}), self.tick)
        for body in (None, [], {}, {"tick_id": 7}, {"tick_id": "x" * 36}, {"tick_id": self.tick + " "}):
            self.assertIsNone(scheduler_tick.parse_tick_id(body))
        scheduler_tick._attempts.clear()
        self.addCleanup(scheduler_tick._attempts.clear)
        allowed = [scheduler_tick.allow_attempt(now=100.0) for _ in range(scheduler_tick.MAX_ATTEMPTS_PER_MINUTE + 1)]
        self.assertEqual(allowed, [True] * scheduler_tick.MAX_ATTEMPTS_PER_MINUTE + [False])
        self.assertTrue(scheduler_tick.allow_attempt(now=160.0))


class TickRouteTests(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryStudioRepository()
        self.runs: list[str] = []
        scheduler_tick._attempts.clear()
        self.addCleanup(scheduler_tick._attempts.clear)
        repository = patch.object(api, "_scheduler_repository", return_value=self.repo)
        repository.start()
        self.addCleanup(repository.stop)

        def run_now(repository, tick_id):
            self.runs.append(tick_id)
            scheduler_tick.run_accepted_tick(
                repository, tick_id, run=lambda _repo: {"status": "no_op", "local_time": "t", "results": []}
            )
        thread = patch.object(scheduler_tick, "start_run_thread", side_effect=run_now)
        thread.start()
        self.addCleanup(thread.stop)
        self.client = TestClient(api.app)

    def test_a_database_tick_is_accepted_once_without_a_user_session(self):
        tick = self.repo.issue_scheduler_tick()
        response = self.client.post(ROUTE, json={"tick_id": tick})
        self.assertEqual((response.status_code, response.json()), (202, {"status": "accepted"}))
        self.assertEqual(self.runs, [tick])
        self.assertEqual(self.repo._scheduler_ticks[tick]["outcome"], "no_op")
        replay = self.client.post(ROUTE, json={"tick_id": tick})
        self.assertEqual((replay.status_code, replay.json()), (403, {"detail": "Not accepted."}))
        self.assertEqual(self.runs, [tick])

    def test_anything_that_is_not_a_fresh_tick_is_refused_the_same_way(self):
        expired = self.repo.issue_scheduler_tick()
        self.repo._scheduler_ticks[expired]["created_at"] -= timedelta(seconds=SCHEDULER_TICK_MAX_AGE_SECONDS + 1)
        bodies = [
            {"json": {"tick_id": "11111111-1111-4111-8111-111111111111"}},
            {"json": {"tick_id": expired}},
            {"json": {"tick_id": "not-a-tick"}},
            {"json": []},
            {"content": b"not json"},
            {"content": b"\xff\xfe"},
            {"content": b"{" + b" " * scheduler_tick.MAX_BODY_BYTES + b"}"},
        ]
        for body in bodies:
            response = self.client.post(ROUTE, **body)
            self.assertEqual((response.status_code, response.json()), (403, {"detail": "Not accepted."}), body)
        self.assertEqual(self.runs, [])
        self.assertEqual(self.client.get(ROUTE).status_code, 405)

    def test_a_tick_that_arrives_during_a_run_is_marked_busy_and_starts_nothing(self):
        tick = self.repo.issue_scheduler_tick()
        self.assertTrue(scheduler_tick.try_begin_run())
        self.addCleanup(lambda: scheduler_tick._run_lock.locked() and scheduler_tick._run_lock.release())
        response = self.client.post(ROUTE, json={"tick_id": tick})
        scheduler_tick._run_lock.release()
        self.assertEqual((response.status_code, response.json()), (202, {"status": "busy"}))
        self.assertEqual(self.runs, [])
        self.assertEqual(self.repo._scheduler_ticks[tick]["outcome"], "busy")

    def test_attempts_are_limited_and_a_database_error_is_not_an_acceptance(self):
        tick = self.repo.issue_scheduler_tick()
        with patch.object(self.repo, "consume_scheduler_tick", side_effect=RuntimeError("down")):
            with self.assertLogs("control_api.main", level="ERROR"):
                self.assertEqual(self.client.post(ROUTE, json={"tick_id": tick}).status_code, 503)
        self.assertEqual(self.runs, [])
        scheduler_tick._attempts.clear()
        codes = [
            self.client.post(ROUTE, json={"tick_id": "x"}).status_code
            for _ in range(scheduler_tick.MAX_ATTEMPTS_PER_MINUTE + 1)
        ]
        self.assertEqual(codes, [403] * scheduler_tick.MAX_ATTEMPTS_PER_MINUTE + [429])

    def test_the_route_stays_out_of_the_published_api_description(self):
        self.assertNotIn(ROUTE, api.app.openapi()["paths"])


class TickThreadTests(unittest.TestCase):
    def test_an_accepted_tick_runs_off_the_request_thread_and_frees_the_reservation(self):
        repo = InMemoryStudioRepository()
        tick = repo.issue_scheduler_tick()
        repo.consume_scheduler_tick(tick)
        seen: list[str] = []

        def fake_run(_repo, **_kwargs):
            seen.append(threading.current_thread().name)
            return {"status": "no_op", "local_time": "t", "results": []}

        self.assertTrue(scheduler_tick.try_begin_run())
        with patch.object(runner, "run_scheduled_publish_slots", side_effect=fake_run):
            thread = scheduler_tick.start_run_thread(repo, tick)
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(thread.daemon)
        self.assertEqual(seen, ["scheduler-tick"])
        self.assertEqual(repo._scheduler_ticks[tick]["outcome"], "no_op")
        self.assertFalse(scheduler_tick._run_lock.locked())


class TickMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = MIGRATION.read_text(encoding="utf-8")

    def test_the_migration_schedules_nothing_and_names_no_deployment(self):
        statements = re.sub(r"(?m)^\s*--.*$", "", self.sql)
        self.assertNotIn("cron.schedule", statements)
        self.assertNotRegex(statements, r"https?://[a-z0-9]")
        self.assertNotRegex(statements, r"(?i)secret|password|apikey|authorization|bearer")
        self.assertIn("create extension if not exists pg_cron with schema pg_catalog;", statements)
        self.assertIn("create extension if not exists pg_net with schema extensions;", statements)

    def test_nothing_is_reachable_with_a_browser_key(self):
        self.assertIn("alter table public.studio_scheduler_ticks enable row level security;", self.sql)
        self.assertIn("revoke all on table public.studio_scheduler_ticks from public, anon, authenticated;", self.sql)
        for signature in (
            "studio_scheduler_tick_reason(timestamptz)",
            "consume_studio_scheduler_tick(uuid)",
            "finish_studio_scheduler_tick(uuid, text, jsonb)",
        ):
            self.assertIn(f"revoke all on function public.{signature} from public, anon, authenticated;", self.sql)
            self.assertIn(f"grant execute on function public.{signature} to service_role;", self.sql)
        self.assertIn(
            "revoke all on function public.send_studio_scheduler_tick(text) "
            "from public, anon, authenticated, service_role;",
            self.sql,
        )
        self.assertNotIn("security definer", self.sql)
        self.assertEqual(self.sql.count("set search_path = ''"), 4)

    def test_the_database_uses_the_same_window_targets_and_outcomes_as_the_worker(self):
        self.assertEqual(runner.MAX_CATCH_UP_SECONDS, 6 * 60 * 60)
        self.assertIn("p_now <= slot_time.slot_start + interval '6 hours'", self.sql)
        self.assertEqual(runner.DISPATCH_EARLY_SECONDS, 25 * 60)
        self.assertIn("when s.next_run_at is null then interval '25 minutes' else interval '0' end", self.sql)
        self.assertEqual(SCHEDULER_TICK_MAX_AGE_SECONDS, 10 * 60)
        self.assertIn("created_at > pg_catalog.now() - interval '10 minutes'", self.sql)
        targets = re.search(r"s\.target_key in \(([^)]*)\)", self.sql).group(1)
        self.assertEqual(set(re.findall(r"'([a-z_]+)'", targets)), set(runner.PUBLISH_TARGETS))
        outcomes = re.search(r"outcome text check \(outcome in \(([^)]*)\)\)", self.sql).group(1)
        self.assertEqual(set(re.findall(r"'([a-z_]+)'", outcomes)), set(SCHEDULER_TICK_OUTCOMES))
        self.assertIn("(s.last_run_at is null or s.last_run_at < slot_time.slot_start)", self.sql)
        self.assertIn("slot_time.slot_start >= s.next_run_at - interval '1 second'", self.sql)
        self.assertIn("timeout_milliseconds := 150000", self.sql)
        self.assertIn("t.created_at > pg_catalog.now() - interval '5 minutes'", self.sql)


if __name__ == "__main__":
    unittest.main()
