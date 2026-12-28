import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from control_api.main import app, get_authenticated_context
from control_api.runtime_health import build_account_health, build_scheduler_health

UTC = timezone.utc


def schedule_for(now: datetime, *, local_time: str = "21:00", next_run: datetime | None = None) -> dict:
    return {
        "enabled": True,
        "target_key": "facebook_news_publish",
        "timezone": "Asia/Amman",
        "schedule_slots": [{"local_time": local_time, "weekdays": [now.astimezone().weekday()]}],
        "next_run_at": (next_run or now).isoformat(),
        "last_run_at": None,
    }


class SchedulerRuntimeHealthTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 18, 15, tzinfo=UTC)

    def test_no_enabled_schedule_and_no_tick_is_normal_idle(self):
        result = build_scheduler_health([], [], None, now=self.now)
        self.assertEqual(result["status"], "idle")
        self.assertFalse(result["warning"])
        self.assertIsNone(result["last_tick_at"])

    def test_future_schedule_is_reported_as_scheduled_not_stale(self):
        next_run = self.now + timedelta(hours=2)
        schedule = schedule_for(self.now, local_time="23:15", next_run=next_run)
        result = build_scheduler_health([schedule], [], None, now=self.now)
        self.assertEqual(result["status"], "scheduled")
        self.assertFalse(result["warning"])
        self.assertEqual(result["enabled_publish_schedules"], 1)
        self.assertEqual(result["next_run_at"], next_run.isoformat())

    def test_due_schedule_with_recent_no_op_tick_is_healthy(self):
        slot = self.now - timedelta(minutes=15)
        schedule = schedule_for(self.now, local_time="21:00", next_run=slot)
        tick = {
            "created_at": (self.now - timedelta(minutes=2)).isoformat(),
            "received_at": (self.now - timedelta(minutes=1)).isoformat(),
            "finished_at": (self.now - timedelta(seconds=20)).isoformat(),
            "outcome": "no_op",
        }
        result = build_scheduler_health([schedule], [], tick, now=self.now)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["warning"])
        self.assertEqual(result["last_outcome_label"], "لا يوجد منشور جاهز؛ الفحص اكتمل بنجاح")
        self.assertEqual(result["due_publish_slots"], 1)

    def test_due_schedule_without_a_recent_tick_warns_that_polling_may_have_stopped(self):
        slot = self.now - timedelta(minutes=15)
        schedule = schedule_for(self.now, local_time="21:00", next_run=slot)
        tick = {
            # This successful tick predates the due slot; it cannot prove that
            # the currently due schedule was evaluated.
            "created_at": (self.now - timedelta(minutes=45)).isoformat(),
            "received_at": (self.now - timedelta(minutes=44)).isoformat(),
            "finished_at": (self.now - timedelta(minutes=43)).isoformat(),
            "outcome": "no_op",
        }
        result = build_scheduler_health([schedule], [], tick, now=self.now)
        self.assertEqual(result["due_publish_slots"], 1)
        self.assertEqual(result["status"], "warning")
        self.assertTrue(result["warning"])
        self.assertIn("لم تصل إشارة", result["message"])

    def test_recent_failed_or_blocked_tick_is_a_warning(self):
        tick = {
            "created_at": (self.now - timedelta(minutes=1)).isoformat(),
            "received_at": (self.now - timedelta(seconds=50)).isoformat(),
            "finished_at": (self.now - timedelta(seconds=20)).isoformat(),
            "outcome": "blocked",
        }
        result = build_scheduler_health([], [], tick, now=self.now)
        self.assertEqual(result["status"], "warning")
        self.assertTrue(result["warning"])

    def test_unfinished_recent_tick_is_running_then_warns_if_stuck(self):
        recent = {
            "created_at": (self.now - timedelta(minutes=2)).isoformat(),
            "received_at": (self.now - timedelta(minutes=1)).isoformat(),
            "finished_at": None,
            "outcome": None,
        }
        result = build_scheduler_health([], [], recent, now=self.now)
        self.assertEqual(result["status"], "running")
        stale = {
            **recent,
            "created_at": (self.now - timedelta(minutes=15)).isoformat(),
            "received_at": (self.now - timedelta(minutes=14)).isoformat(),
        }
        result = build_scheduler_health([], [], stale, now=self.now)
        self.assertEqual(result["status"], "warning")

    def test_completed_no_op_tick_during_catch_up_window_clears_a_late_slot_warning(self):
        slot = self.now - timedelta(hours=6, minutes=1)
        schedule = schedule_for(self.now, local_time="15:14", next_run=slot)
        tick = {
            "created_at": (slot + timedelta(minutes=5)).isoformat(),
            "received_at": (slot + timedelta(minutes=6)).isoformat(),
            "finished_at": (slot + timedelta(minutes=7)).isoformat(),
            "outcome": "no_op",
        }
        result = build_scheduler_health([schedule], [], tick, now=self.now)
        self.assertFalse(result["warning"])
        self.assertEqual(result["status"], "scheduled")

    def test_due_queued_job_without_recent_tick_warns(self):
        job = {
            "status": "queued",
            "scheduled_for": (self.now - timedelta(minutes=12)).isoformat(),
        }
        result = build_scheduler_health([], [job], None, now=self.now)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["active_publish_jobs"], 1)

    def test_tick_log_unavailable_is_not_reported_as_healthy(self):
        result = build_scheduler_health([], [], None, now=self.now, tick_log_available=False)
        self.assertEqual(result["status"], "unknown")
        self.assertTrue(result["warning"])

    def test_expired_catch_up_window_is_reported_as_missed(self):
        slot = self.now - timedelta(hours=6, minutes=1)
        schedule = schedule_for(self.now, local_time="15:14", next_run=slot)
        result = build_scheduler_health([schedule], [], None, now=self.now)
        self.assertEqual(result["status"], "warning")
        self.assertIn("تجاوز موعد", result["message"])


class AccountRuntimeHealthTests(unittest.TestCase):
    def test_connected_youtube_account_with_unexpected_name_needs_review(self):
        accounts = build_account_health([{
            "platform": "youtube",
            "account_name": "D.r Assefa Tarawneh 3",
            "connection_status": "connected",
            "created_at": "2026-12-28T17:03:02+00:00",
        }])
        youtube = next(item for item in accounts if item["platform"] == "youtube")
        self.assertEqual(youtube["status"], "needs_review")
        self.assertEqual(youtube["status_label"], "مرتبط — يحتاج تحقق")
        self.assertIn("HT STUDIO DESIGN", youtube["attention_reason"])

    def test_account_summary_uses_only_latest_approved_owner_connections(self):
        rows = [
            {
                "platform": "youtube",
                "account_name": "HT STUDIO DESIGN",
                "connection_status": "connected",
                "created_at": "2026-12-27T10:00:00+00:00",
                "access_token_ciphertext": "must-not-leak",
            },
            {
                "platform": "youtube",
                "account_name": "Old channel",
                "connection_status": "revoked",
                "created_at": "2026-12-20T10:00:00+00:00",
            },
            {
                "platform": "instagram",
                "external_account_id": "17841403590067206",
                "account_name": "hatemalitarawneh",
                "connection_status": "connected",
                "created_at": "2026-12-27T10:00:00+00:00",
            },
            {
                "platform": "instagram",
                "external_account_id": "17841400000000000",
                "account_name": "unapproved",
                "connection_status": "connected",
                "created_at": "2026-12-28T10:00:00+00:00",
            },
            {
                "platform": "facebook",
                "external_account_id": "1626432154290530",
                "account_name": "نشمي أونلاين",
                "connection_status": "revoked",
                "created_at": "2026-12-27T10:00:00+00:00",
            },
        ]
        accounts = build_account_health(rows)
        by_platform = {item["platform"]: item for item in accounts}
        self.assertEqual(by_platform["youtube"]["account_name"], "HT STUDIO DESIGN")
        self.assertEqual(by_platform["youtube"]["status"], "connected")
        self.assertEqual(by_platform["instagram"]["account_name"], "hatemalitarawneh")
        self.assertEqual(by_platform["facebook"]["status"], "attention")
        self.assertEqual(len(accounts), 3)
        self.assertNotIn("access_token_ciphertext", by_platform["youtube"])


class RuntimeHealthApiTests(unittest.TestCase):
    def tearDown(self):
        app.dependency_overrides.clear()

    @staticmethod
    def _query(rows):
        query = MagicMock()
        query.select.return_value = query
        query.eq.return_value = query
        query.order.return_value = query
        query.limit.return_value = query
        query.execute.return_value = SimpleNamespace(data=rows)
        return query

    def test_runtime_health_is_authenticated_owner_scoped_and_secret_safe(self):
        connections = self._query([
            {
                "platform": "youtube",
                "account_name": "HT STUDIO DESIGN",
                "connection_status": "connected",
                "created_at": "2026-12-27T10:00:00+00:00",
            },
            {
                "platform": "facebook",
                "external_account_id": "1626432154290530",
                "account_name": "نشمي أونلاين",
                "connection_status": "connected",
                "created_at": "2026-12-27T10:00:00+00:00",
            },
            {
                "platform": "instagram",
                "external_account_id": "17841403590067206",
                "account_name": "hatemalitarawneh",
                "connection_status": "connected",
                "created_at": "2026-12-27T10:00:00+00:00",
            },
        ])
        ticks = self._query([{
            "created_at": "2026-12-28T18:00:00+00:00",
            "reason": "slot_due",
            "received_at": "2026-12-28T18:00:20+00:00",
            "finished_at": "2026-12-28T18:00:30+00:00",
            "outcome": "no_op",
            "detail": {"secret": "must-not-leak"},
        }])
        client = MagicMock()
        client.table.side_effect = [connections, ticks]
        user = SimpleNamespace(id="owner-A")
        app.dependency_overrides[get_authenticated_context] = lambda: (user, client)
        repository = MagicMock()
        repository.list_schedules.return_value = []
        repository.list_publish_jobs.return_value = []
        with patch("control_api.main.SupabaseStudioRepository", return_value=repository):
            response = TestClient(app).get(
                "/api/v1/studio/runtime-health",
                headers={"Authorization": "Bearer test-token"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "private, no-store")
        self.assertEqual(response.json()["status"], "ok")
        self.assertEqual(response.json()["scheduler"]["last_outcome"], "no_op")
        self.assertEqual(len(response.json()["accounts"]), 3)
        serialized = response.text
        self.assertNotIn("detail", serialized)
        self.assertNotIn("must-not-leak", serialized)
        self.assertNotIn("ciphertext", serialized)
        connections.eq.assert_called_once_with("owner_user_id", "owner-A")
        self.assertIn("created_at", connections.select.call_args.args[0])

    def test_runtime_health_requires_authentication(self):
        response = TestClient(app).get("/api/v1/studio/runtime-health")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
