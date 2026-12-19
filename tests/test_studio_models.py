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

    def test_live_execution_mode_is_rejected_by_request_model(self):
        with self.assertRaises(ValidationError):
            StudioAutomationScheduleUpdate.model_validate({"execution_mode": "live"})

    def test_enabled_schedule_requires_slots(self):
        with self.assertRaises(ValidationError):
            StudioAutomationScheduleUpdate.model_validate({"enabled": True})

    def test_schedule_rejects_invalid_weekdays_and_duplicate_slots(self):
        with self.assertRaises(ValidationError):
            StudioAutomationScheduleUpdate.model_validate({"schedule_slots": [{"local_time": "09:00", "weekdays": [7]}]})
        with self.assertRaises(ValidationError):
            StudioAutomationScheduleUpdate.model_validate({"schedule_slots": [
                {"local_time": "09:00", "weekdays": [0, 1]},
                {"local_time": "09:00", "weekdays": [0, 1]},
            ]})

    def test_draft_rejects_non_https_asset_url(self):
        with self.assertRaises(ValidationError):
            StudioDraftUpsert.model_validate({
                "id": "draft-1", "asset_url": "http://example.com/media.jpg",
                "payload": {},
            })


if __name__ == "__main__":
    unittest.main()
