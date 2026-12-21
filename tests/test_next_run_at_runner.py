from datetime import datetime, timezone
import unittest

from workers.runner import _candidate_due_slots

OWNER = "00000000-0000-4000-8000-000000000001"


class NextRunAtRunnerTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "owner_user_id": OWNER,
            "target_key": "facebook_news_publish",
            "enabled": True,
            "execution_mode": "dry_run",
            "approval_mode": "manual",
            "require_approval": True,
            "timezone": "Asia/Amman",
            "schedule_slots": [{"local_time": "08:23", "weekdays": [0]}],
            "next_run_at": "2026-12-21T05:23:00+00:00",
        }

    def test_next_run_at_is_authoritative_when_due(self):
        now = datetime(2026, 12, 21, 5, 25, tzinfo=timezone.utc)
        self.assertEqual(
            _candidate_due_slots([self.row], OWNER, now, None, False),
            ["08:23"],
        )

    def test_future_next_run_at_is_not_triggered_by_slot_window(self):
        now = datetime(2026, 12, 21, 5, 15, tzinfo=timezone.utc)
        self.assertEqual(
            _candidate_due_slots([self.row], OWNER, now, None, False),
            [],
        )


if __name__ == "__main__":
    unittest.main()
