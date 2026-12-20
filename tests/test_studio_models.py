from __future__ import annotations

import unittest
from pydantic import ValidationError

from control_api.studio_models import StudioAutomationScheduleUpdate, StudioDraftUpsert


class StudioRequestModelTests(unittest.TestCase):
    def test_schedule_defaults_to_disabled_dry_run_and_approval_required(self):
        model = StudioAutomationScheduleUpdate()
        self.assertFalse(model.enabled)
        self.assertEqual(model.execution_mode, "dry_run")
        self.assertTrue(model.require_approval)
        self.assertEqual(model.timezone, "Asia/Amman")

    def test_live_execution_mode_and_auto_approval_are_supported_explicitly(self):
        model = StudioAutomationScheduleUpdate.model_validate({
            "execution_mode": "live",
            "approval_mode": "auto",
        })
        self.assertEqual(model.execution_mode, "live")
        self.assertEqual(model.approval_mode, "auto")
        self.assertTrue(model.require_approval)

    def test_approval_mode_defaults_to_manual_and_rejects_unknown_values(self):
        model = StudioAutomationScheduleUpdate()
        self.assertEqual(model.approval_mode, "manual")
        with self.assertRaises(ValidationError):
            StudioAutomationScheduleUpdate.model_validate({"approval_mode": "skip"})

    def test_enabled_schedule_requires_slots(self):
        with self.assertRaises(ValidationError):
            StudioAutomationScheduleUpdate.model_validate({"enabled": True})

    def test_schedule_rejects_invalid_weekdays_and_deduplicates_times(self):
        with self.assertRaises(ValidationError):
            StudioAutomationScheduleUpdate.model_validate({"schedule_slots": [{"local_time": "09:00", "weekdays": [7]}]})
        model = StudioAutomationScheduleUpdate.model_validate({"schedule_slots": [
            {"local_time": "09:00", "weekdays": [0, 1]},
            {"local_time": "09:00", "weekdays": [0, 1]},
            {"local_time": "09:00", "weekdays": [2]},
        ]})
        self.assertEqual(len(model.schedule_slots), 1)
        self.assertEqual(model.schedule_slots[0].weekdays, [0, 1, 2])
        with self.assertRaises(ValidationError):
            StudioAutomationScheduleUpdate.model_validate({"schedule_slots": [
                {"local_time": value, "weekdays": [0]}
                for value in ("08:00", "09:00", "10:00", "11:00", "12:00", "13:00")
            ]})

    def test_draft_rejects_non_https_asset_url(self):
        with self.assertRaises(ValidationError):
            StudioDraftUpsert.model_validate({
                "id": "draft-1", "asset_url": "http://example.com/media.jpg",
                "payload": {},
            })


if __name__ == "__main__":
    unittest.main()
