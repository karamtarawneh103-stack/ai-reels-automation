\
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from control_api.schedule_timezone import ScheduleTimezoneError, ensure_no_seasonal_offset, next_local_run_for_slots


class ScheduleTimezoneTests(unittest.TestCase):
    def test_next_local_run_uses_amman_timezone_and_returns_utc(self):
        now = datetime(2026, 12, 19, 4, 0, tzinfo=timezone.utc)
        result = next_local_run_for_slots(
            [{"local_time": "09:00", "weekdays": [5]}, {"local_time": "16:00", "weekdays": [5]}],
            "Asia/Amman", now=now,
        )
        self.assertEqual(result, datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc))

    def test_next_run_across_slots_chooses_earliest_utc_occurrence(self):
        now = datetime(2026, 12, 19, 4, 0, tzinfo=timezone.utc)
        result = next_local_run_for_slots(
            [{"local_time": "16:00", "weekdays": [5]}, {"local_time": "09:00", "weekdays": [5]}],
            "Asia/Amman", now=now,
        )
        self.assertEqual(result, datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc))

    def test_naive_now_is_rejected(self):
        with self.assertRaises(ScheduleTimezoneError):
            next_local_run_for_slots([{"local_time": "09:00", "weekdays": [5]}], now=datetime(2026, 12, 19, 4, 0))

    def test_non_amman_timezone_is_rejected(self):
        with self.assertRaises(ScheduleTimezoneError):
            next_local_run_for_slots([{"local_time": "09:00", "weekdays": [5]}], "Europe/London")

    def test_dst_timezone_is_rejected(self):
        with self.assertRaisesRegex(ScheduleTimezoneError, "changes UTC offset"):
            ensure_no_seasonal_offset("America/New_York", 2026)

    def test_unknown_timezone_is_rejected(self):
        with self.assertRaises(ScheduleTimezoneError):
            ensure_no_seasonal_offset("Mars/Olympus", 2026)

    def test_invalid_time_weekday_and_duplicate_slots_are_rejected(self):
        for slots in (
            [{"local_time": "24:00", "weekdays": [5]}],
            [{"local_time": "09:00", "weekdays": [7]}],
            [{"local_time": "09:00", "weekdays": [5]}, {"local_time": "09:00", "weekdays": [5]}],
        ):
            with self.subTest(slots=slots), self.assertRaises(ScheduleTimezoneError):
                next_local_run_for_slots(slots)


if __name__ == "__main__":
    unittest.main()
