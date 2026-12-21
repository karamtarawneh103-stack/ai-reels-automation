from __future__ import annotations

import ast
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from control_api.schedule_timezone import ScheduleTimezoneError

_SOURCE = Path(__file__).resolve().parents[1] / "control_api" / "main.py"
_TREE = ast.parse(_SOURCE.read_text(encoding="utf-8"))
_WANTED = {
    "FACEBOOK_APPROVED_PAGE_ID",
    "INSTAGRAM_APPROVED_ACCOUNT_ID",
    "MAX_CUSTOM_SCHEDULE_SLOTS",
    "_is_approved_meta_account",
    "_normalize_custom_schedule_slots",
    "_compute_next_run_safe",
}
_NODES = [
    node for node in _TREE.body
    if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in _WANTED)
    or (isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id in _WANTED for target in node.targets
    ))
]
_NAMESPACE = {
    "Any": Any,
    "re": re,
    "datetime": datetime,
    "timezone": timezone,
    "timedelta": timedelta,
    "ZoneInfo": ZoneInfo,
    "ZoneInfoNotFoundError": ZoneInfoNotFoundError,
    "ScheduleTimezoneError": ScheduleTimezoneError,
}
exec(compile(ast.fix_missing_locations(ast.Module(body=_NODES, type_ignores=[])), str(_SOURCE), "exec"), _NAMESPACE)
FACEBOOK_APPROVED_PAGE_ID = _NAMESPACE["FACEBOOK_APPROVED_PAGE_ID"]
INSTAGRAM_APPROVED_ACCOUNT_ID = _NAMESPACE["INSTAGRAM_APPROVED_ACCOUNT_ID"]
_compute_next_run_safe = _NAMESPACE["_compute_next_run_safe"]
_is_approved_meta_account = _NAMESPACE["_is_approved_meta_account"]
_normalize_custom_schedule_slots = _NAMESPACE["_normalize_custom_schedule_slots"]


class CustomScheduleTests(unittest.TestCase):
    def test_custom_time_and_time_formats_compute_amman_next_run(self):
        now = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
        for value in ("8:23", "08:23", "08:23:00"):
            with self.subTest(value=value):
                result = _compute_next_run_safe(
                    [{"local_time": value, "weekdays": [0]}], "Asia/Amman", now
                )
                self.assertEqual(result, datetime(2026, 12, 21, 5, 23, tzinfo=timezone.utc))

    def test_invalid_times_are_rejected(self):
        now = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
        for value in ("24:00", "8:3", "08:60", "08:23:99", "bad"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _compute_next_run_safe(
                    [{"local_time": value, "weekdays": [0]}], "Asia/Amman", now
                )

    def test_amman_uses_utc_plus_three_when_tzdata_is_missing(self):
        now = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
        # Patch _NAMESPACE directly because _compute_next_run_safe is compiled into it.
        with patch.dict(_NAMESPACE, {"ZoneInfo": lambda _name: (_ for _ in ()).throw(ZoneInfoNotFoundError("missing"))}):
            result = _compute_next_run_safe(
                [{"local_time": "08:23", "weekdays": [0]}], "Asia/Amman", now
            )
        self.assertEqual(result, datetime(2026, 12, 21, 5, 23, tzinfo=timezone.utc))

    def test_unknown_timezone_still_fails_closed_when_tzdata_is_missing(self):
        now = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
        with patch.dict(_NAMESPACE, {"ZoneInfo": lambda _name: (_ for _ in ()).throw(ZoneInfoNotFoundError("missing"))}):
            with self.assertRaises(ScheduleTimezoneError):
                _compute_next_run_safe(
                    [{"local_time": "08:23", "weekdays": [0]}], "Invalid/Timezone", now
                )

    def test_custom_slots_deduplicate_and_cap_at_five(self):
        slots = [
            {"local_time": "08:23", "weekdays": [0, 1]},
            {"local_time": "08:23", "weekdays": [2]},
            {"local_time": "09:00", "weekdays": [0]},
            {"local_time": "10:00", "weekdays": [0]},
            {"local_time": "11:00", "weekdays": [0]},
            {"local_time": "12:00", "weekdays": [0]},
        ]
        normalized = _normalize_custom_schedule_slots(slots)
        self.assertEqual(len(normalized), 5)
        self.assertEqual(normalized[0], {"local_time": "08:23", "weekdays": [0, 1, 2]})
        with self.assertRaises(ValueError):
            _normalize_custom_schedule_slots(slots + [{"local_time": "13:00", "weekdays": [0]}])

    def test_approved_meta_accounts_only(self):
        self.assertTrue(_is_approved_meta_account("facebook", FACEBOOK_APPROVED_PAGE_ID))
        self.assertTrue(_is_approved_meta_account("instagram", INSTAGRAM_APPROVED_ACCOUNT_ID))
        self.assertFalse(_is_approved_meta_account("facebook", "other-page"))
        self.assertFalse(_is_approved_meta_account("instagram", "other-instagram"))
        self.assertFalse(_is_approved_meta_account("facebook", "  "))
        self.assertFalse(_is_approved_meta_account("instagram", None))
        self.assertTrue(_is_approved_meta_account("youtube", "channel-id"))


if __name__ == "__main__":
    unittest.main()
