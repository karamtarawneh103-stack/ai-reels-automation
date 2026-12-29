import unittest
from datetime import datetime, timezone, timedelta

from workers.generators.schedule_slots import (
    PublicationScheduleError,
    next_publication_times,
)

OWNER = "00000000-0000-4000-8000-000000000001"
OTHER = "11111111-1111-4111-8111-111111111111"
AMMAN = timezone(timedelta(hours=3))


def row(owner=OWNER, *, target="facebook_news_publish", times=None, weekdays=None, enabled=True,
        execution_mode="dry_run", require_approval=True, timezone_name="Asia/Amman"):
    return {
        "owner_user_id": owner,
        "target_key": target,
        "enabled": enabled,
        "execution_mode": execution_mode,
        "require_approval": require_approval,
        "timezone": timezone_name,
        "schedule_slots": [
            {"local_time": value, "weekdays": list(weekdays or range(7))}
            for value in (times or ["10:30", "13:45"])
        ],
    }


class PublicationScheduleTests(unittest.TestCase):
    def test_uses_custom_owner_owned_times_not_hardcoded_hours(self):
        after = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
        result = next_publication_times(
            [row(times=["10:30", "13:45", "18:20"])],
            OWNER,
            "facebook_news_publish",
            after,
            2,
        )
        self.assertEqual(
            [item.isoformat() for item in result],
            ["2026-12-19T10:30:00+03:00", "2026-12-19T13:45:00+03:00"],
        )

    def test_ignores_other_owners_schedule_rows(self):
        after = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
        with self.assertRaises(PublicationScheduleError) as caught:
            next_publication_times(
                [row(owner=OTHER)],
                OWNER,
                "facebook_news_publish",
                after,
                2,
            )
        self.assertEqual(caught.exception.error_code, "publication_schedule_missing")

    def test_disabled_schedule_is_rejected(self):
        after = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
        with self.assertRaises(PublicationScheduleError) as caught:
            next_publication_times([row(enabled=False)], OWNER, "facebook_news_publish", after, 2)
        self.assertEqual(caught.exception.error_code, "publication_schedule_disabled")

    def test_live_schedule_with_require_approval_returns_times(self):
        after = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
        result = next_publication_times(
            [row(execution_mode="live", require_approval=True, times=["10:30", "13:45", "18:20"])],
            OWNER,
            "facebook_news_publish",
            after,
            2,
        )
        self.assertEqual(
            [item.isoformat() for item in result],
            ["2026-12-19T10:30:00+03:00", "2026-12-19T13:45:00+03:00"],
        )

    def test_unapproved_schedule_is_rejected(self):
        after = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
        for unsafe in (
            row(execution_mode="dry_run", require_approval=False),
            row(execution_mode="live", require_approval=False),
        ):
            with self.subTest(unsafe=unsafe):
                with self.assertRaises(PublicationScheduleError) as caught:
                    next_publication_times([unsafe], OWNER, "facebook_news_publish", after, 2)
                self.assertEqual(caught.exception.error_code, "publication_schedule_unsafe")

    def test_unknown_execution_mode_is_rejected(self):
        after = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
        for mode in ("auto", "staging", "", None):
            with self.subTest(execution_mode=mode):
                with self.assertRaises(PublicationScheduleError) as caught:
                    next_publication_times(
                        [row(execution_mode=mode, require_approval=True)],
                        OWNER,
                        "facebook_news_publish",
                        after,
                        2,
                    )
                self.assertEqual(caught.exception.error_code, "publication_schedule_unsafe")

    def test_non_amman_timezone_is_rejected(self):
        after = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
        with self.assertRaises(PublicationScheduleError) as caught:
            next_publication_times([row(timezone_name="UTC")], OWNER, "facebook_news_publish", after, 2)
        self.assertEqual(caught.exception.error_code, "publication_schedule_timezone_invalid")

    def test_weekday_rules_and_next_day_are_respected(self):
        after = datetime(2026, 12, 19, 20, 0, tzinfo=AMMAN)  # Saturday
        result = next_publication_times(
            [row(times=["08:15"], weekdays=[6])],  # Sunday only
            OWNER,
            "facebook_news_publish",
            after,
            1,
        )
        self.assertEqual(result[0].isoformat(), "2026-12-20T08:15:00+03:00")

    def test_slots_at_or_before_generation_time_are_skipped(self):
        after = datetime(2026, 12, 19, 13, 45, tzinfo=AMMAN)
        result = next_publication_times(
            [row(times=["10:30", "13:45", "18:20"])],
            OWNER,
            "facebook_news_publish",
            after,
            1,
        )
        self.assertEqual(result[0].isoformat(), "2026-12-19T18:20:00+03:00")

    def test_duplicate_schedule_rows_fail_closed(self):
        after = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
        with self.assertRaises(PublicationScheduleError) as caught:
            next_publication_times(
                [row(), row(times=["11:00"])],
                OWNER,
                "facebook_news_publish",
                after,
                2,
            )
        self.assertEqual(caught.exception.error_code, "publication_schedule_ambiguous")

    def test_insufficient_future_slots_fail_closed(self):
        after = datetime(2026, 12, 19, 23, 0, tzinfo=AMMAN)
        with self.assertRaises(PublicationScheduleError) as caught:
            next_publication_times(
                [row(times=["08:00"], weekdays=[5])],
                OWNER,
                "facebook_news_publish",
                after,
                10,
            )
        self.assertEqual(caught.exception.error_code, "publication_schedule_insufficient_slots")

    def test_naive_datetime_and_invalid_owner_fail_closed(self):
        with self.assertRaises(PublicationScheduleError):
            next_publication_times([row()], OWNER, "facebook_news_publish", datetime(2026, 12, 19), 2)
        with self.assertRaises(PublicationScheduleError):
            next_publication_times([row()], "not-a-uuid", "facebook_news_publish", datetime(2026, 12, 19, 7, tzinfo=AMMAN), 2)


if __name__ == "__main__":
    unittest.main()
