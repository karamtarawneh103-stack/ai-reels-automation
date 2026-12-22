"""A slot the scheduler reaches late still runs, once; a stale pointer never stalls a schedule."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_automation_workflow import handler_factory, make_approved_facebook_repo  # noqa: E402

from control_api.studio_repository import InMemoryStudioRepository  # noqa: E402
from workers.runner import (  # noqa: E402
    MAX_CATCH_UP_SECONDS,
    _candidate_due_slots,
    catch_up_seconds,
    check_due_gate,
    main,
)

OWNER = "00000000-0000-4000-8000-000000000001"
AMMAN = ZoneInfo("Asia/Amman")
MIGRATIONS = Path(__file__).resolve().parents[1] / "supabase" / "migrations"
EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]


def row(target="instagram_reels_publish", times=("09:00",), **fields):
    data = {
        "id": f"schedule-{target}",
        "owner_user_id": OWNER,
        "target_key": target,
        "enabled": True,
        "execution_mode": "live",
        "approval_mode": "auto",
        "require_approval": True,
        "timezone": "Asia/Amman",
        "schedule_slots": [{"local_time": value, "weekdays": EVERY_DAY} for value in times],
    }
    data.update(fields)
    return data


def due(rows, now, mode="scheduled"):
    return _candidate_due_slots(rows, OWNER, now, None, False, execution_mode=mode)


class CatchUpWindowTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"HT_STUDIO_CATCH_UP_MINUTES": ""}, clear=False)
        env.start()
        self.addCleanup(env.stop)

    def test_catch_up_setting_is_clamped_and_defaults_to_six_hours(self):
        self.assertEqual(MAX_CATCH_UP_SECONDS, 6 * 60 * 60)
        self.assertEqual(catch_up_seconds(), 6 * 60 * 60)
        self.assertEqual(catch_up_seconds("120"), 2 * 60 * 60)
        self.assertEqual(catch_up_seconds("5"), 25 * 60)
        self.assertEqual(catch_up_seconds("9000"), 6 * 60 * 60)
        self.assertEqual(catch_up_seconds("soon"), 6 * 60 * 60)

    def test_stale_pointer_from_a_missed_slot_no_longer_stalls_the_schedule(self):
        # The stored state found in production: the 09:00 slot of 22 December was never
        # reached, the pointer stayed on it, and nothing ever ran.
        stale = row(times=("09:00", "15:00", "21:00"), next_run_at="2026-12-22T06:00:00+00:00", last_run_at=None)
        self.assertEqual(due([stale], datetime(2026, 12, 22, 15, 38, tzinfo=AMMAN)), ["15:00"])
        self.assertEqual(due([stale], datetime(2026, 12, 23, 9, 5, tzinfo=AMMAN)), ["09:00"])
        self.assertEqual(due([stale], datetime(2026, 12, 23, 8, 59, tzinfo=AMMAN)), [])

    def test_several_missed_slots_are_caught_up_once_by_the_latest(self):
        missed = row(times=("09:00", "12:00"), next_run_at="2026-12-22T06:00:00+00:00")
        self.assertEqual(due([missed], datetime(2026, 12, 22, 13, 0, tzinfo=AMMAN)), ["12:00"])

    def test_a_slot_is_dropped_after_six_hours_and_never_carried_to_the_next_day(self):
        missed = row(times=("09:00",), next_run_at="2026-12-22T06:00:00+00:00")
        self.assertEqual(due([missed], datetime(2026, 12, 22, 15, 0, tzinfo=AMMAN)), ["09:00"])
        self.assertEqual(due([missed], datetime(2026, 12, 22, 15, 1, tzinfo=AMMAN)), [])
        evening = row(times=("21:00",), next_run_at="2026-12-22T18:00:00+00:00")
        self.assertEqual(due([evening], datetime(2026, 12, 22, 23, 59, tzinfo=AMMAN)), ["21:00"])
        self.assertEqual(due([evening], datetime(2026, 12, 23, 0, 30, tzinfo=AMMAN)), [])

    def test_a_handled_slot_is_not_run_again_even_if_the_pointer_was_not_advanced(self):
        handled = row(times=("09:00",), next_run_at="2026-12-22T06:00:00+00:00", last_run_at="2026-12-22T06:07:00+00:00")
        self.assertEqual(due([handled], datetime(2026, 12, 22, 9, 17, tzinfo=AMMAN)), [])
        self.assertEqual(due([handled], datetime(2026, 12, 23, 9, 2, tzinfo=AMMAN)), ["09:00"])

    def test_a_slot_added_after_its_time_waits_for_its_next_occurrence(self):
        # Saved at 10:00 with a new 09:30 slot: the pointer already names 15:00.
        edited = row(times=("09:30", "15:00"), next_run_at="2026-12-22T12:00:00+00:00", last_run_at="2026-12-21T12:03:00+00:00")
        self.assertEqual(due([edited], datetime(2026, 12, 22, 10, 5, tzinfo=AMMAN)), [])
        self.assertEqual(due([edited], datetime(2026, 12, 22, 15, 2, tzinfo=AMMAN)), ["15:00"])

    def test_pointer_rows_never_start_early_and_unreadable_pointers_are_skipped(self):
        pointed = row(times=("09:00",), next_run_at="2026-12-22T06:00:00+00:00")
        self.assertEqual(due([pointed], datetime(2026, 12, 22, 8, 50, tzinfo=AMMAN)), [])
        legacy = row(times=("09:00",))
        self.assertEqual(due([legacy], datetime(2026, 12, 22, 8, 50, tzinfo=AMMAN)), ["09:00"])
        self.assertEqual(due([row(next_run_at="not-a-date")], datetime(2026, 12, 22, 9, 5, tzinfo=AMMAN)), [])
        self.assertEqual(due([row(next_run_at="2026-12-22T06:00:00")], datetime(2026, 12, 22, 9, 5, tzinfo=AMMAN)), [])

    def test_two_schedules_sharing_a_time_are_tracked_separately(self):
        class Repo:
            def __init__(self, rows):
                self.rows = rows

            def list_schedules(self, _owner):
                return self.rows

        done = row("facebook_news_publish", next_run_at="2026-12-22T06:00:00+00:00", last_run_at="2026-12-22T06:07:00+00:00")
        waiting = row("instagram_reels_publish", next_run_at="2026-12-22T06:00:00+00:00")
        gate = check_due_gate(
            Repo([done, waiting]), OWNER, allowed_owner_ids=(OWNER,),
            now=datetime(2026, 12, 22, 9, 17, tzinfo=AMMAN), execution_mode="scheduled",
        )
        self.assertTrue(gate["needs_run"])
        self.assertEqual(gate["due_slots"], ["09:00"])
        self.assertEqual(gate["due_targets"], ["instagram_reels_publish"])


class CatchUpEndToEndTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER, "HT_STUDIO_CATCH_UP_MINUTES": ""}, clear=False)
        env.start()
        self.addCleanup(env.stop)

    def _run(self, repo, now, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(
                [*args, "--mode", "dry_run", "--target-key", "facebook_news_publish"],
                repository_factory=lambda: repo, handlers_factory=handler_factory, now=now,
            )
        return code, json.loads(output.getvalue())

    def test_an_approved_job_runs_when_the_scheduler_arrives_two_hours_late_and_only_once(self):
        late = datetime(2026, 12, 19, 13, 40, tzinfo=AMMAN)   # the slot was 11:30
        repo, approval, _scheduled = make_approved_facebook_repo(run_time=late)
        code, result = self._run(repo, late, "--run")
        self.assertEqual((code, result["status"]), (0, "completed"))
        self.assertEqual(repo._jobs[0]["status"], "dry_run_completed")
        self.assertEqual(repo.get_approval(OWNER, approval["id"])["status"], "dry_run_completed")

        # The next delivery ten minutes later finds nothing left to do for that slot.
        again = late + timedelta(minutes=10)
        repo._now = lambda: again.astimezone(timezone.utc)
        with patch.object(repo, "enqueue_scheduled_job", side_effect=AssertionError("slot handled twice")):
            code, result = self._run(repo, again, "--check-gate")
            self.assertEqual(code, 0)
            self.assertFalse(result["needs_run"])
            code, result = self._run(repo, again, "--run")
        self.assertEqual(code, 0)
        self.assertEqual(len(repo._jobs), 1)

    def test_a_slot_older_than_the_catch_up_time_is_left_alone(self):
        repo, _approval, _scheduled = make_approved_facebook_repo(run_time=datetime(2026, 12, 19, 13, 40, tzinfo=AMMAN))
        still_in_time = datetime(2026, 12, 19, 17, 30, tzinfo=AMMAN)   # the slot was 11:30
        code, result = self._run(repo, still_in_time, "--check-gate")
        self.assertTrue(result["needs_run"])
        too_late = datetime(2026, 12, 19, 17, 31, tzinfo=AMMAN)
        repo._now = lambda: too_late.astimezone(timezone.utc)
        code, result = self._run(repo, too_late, "--check-gate")
        self.assertEqual(code, 0)
        self.assertFalse(result["needs_run"])
        code, result = self._run(repo, too_late, "--run")
        self.assertEqual(code, 0)
        self.assertEqual(repo._jobs[0]["status"], "queued")

    def test_in_memory_enqueue_uses_the_same_window_as_the_database_function(self):
        repo = InMemoryStudioRepository()
        schedule = repo.save_schedule({
            "p_owner_user_id": OWNER, "p_target_key": "facebook_news_publish", "p_enabled": True,
            "p_execution_mode": "dry_run", "p_require_approval": True, "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{"local_time": "11:30", "weekdays": EVERY_DAY}],
        })
        day = datetime(2026, 12, 19, tzinfo=AMMAN).date()
        slot = datetime(2026, 12, 19, 11, 30, tzinfo=AMMAN)

        def status_at(moment):
            repo._now = lambda: moment.astimezone(timezone.utc)
            return repo.enqueue_scheduled_job(schedule["id"], day, "11:30", slot)["status"]

        self.assertNotEqual(status_at(slot + timedelta(hours=6)), "outside_dispatch_window")
        self.assertEqual(status_at(slot + timedelta(hours=6, seconds=1)), "outside_dispatch_window")
        self.assertNotEqual(status_at(slot - timedelta(minutes=25)), "outside_dispatch_window")
        self.assertEqual(status_at(slot - timedelta(minutes=25, seconds=1)), "outside_dispatch_window")


class CatchUpMigrationTests(unittest.TestCase):
    def test_migration_changes_only_the_window_of_the_enqueue_function(self):
        def function_text(name):
            sql = (MIGRATIONS / name).read_text(encoding="utf-8")
            start = sql.index("create or replace function public.enqueue_scheduled_studio_job(")
            return sql, sql[start:sql.index("$function$;", start)]

        _previous_sql, previous = function_text("20261219142655_studio_live_auto_approval.sql")
        new_sql, current = function_text("20261223000100_studio_schedule_catch_up.sql")
        old_check = "    if pg_catalog.abs(pg_catalog.date_part('epoch', pg_catalog.now() - v_expected)) > 1500 then\n"
        new_check = (
            "    -- Up to 25 minutes early (scheduler jitter) and up to 6 hours late (catch-up).\n"
            "    if pg_catalog.date_part('epoch', pg_catalog.now() - v_expected) < -1500\n"
            "       or pg_catalog.date_part('epoch', pg_catalog.now() - v_expected) > 21600 then\n"
        )
        self.assertEqual(previous.count(old_check), 1)
        self.assertEqual(current, previous.replace(old_check, new_check))

        lowered = new_sql.lower()
        self.assertTrue(lowered.lstrip().startswith("--"))
        self.assertIn("\nbegin;\n", lowered)
        self.assertTrue(lowered.rstrip().endswith("commit;"))
        self.assertEqual(lowered.count("create or replace function"), 1)
        self.assertNotRegex(lowered, r"\b(drop|truncate|delete\s+from|alter\s+table|create\s+table)\b")
        signature = "public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz)"
        self.assertIn(f"revoke all on function {signature} from public, anon, authenticated;", lowered)
        self.assertIn(f"grant execute on function {signature} to service_role;", lowered)
        self.assertEqual(lowered.count("grant "), 1)


if __name__ == "__main__":
    unittest.main()
