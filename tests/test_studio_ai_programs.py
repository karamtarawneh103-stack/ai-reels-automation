from __future__ import annotations

import unittest

from control_api.studio_ai_programs import (
    AIProgramInput,
    AIProgramValidationError,
    build_new_program_record,
    can_record_execution,
    compute_topic_fingerprint,
    evaluate_publish_authorization,
    normalize_schedule_slots,
    select_next_topic,
)


class TestStudioAIPrograms(unittest.TestCase):
    def test_new_program_forces_safe_defaults(self) -> None:
        record = build_new_program_record(
            "11111111-1111-1111-1111-111111111111",
            AIProgramInput(
                name="برنامج الأخبار اليومية",
                content_source="custom_prompt",
                target_platforms=["facebook", "instagram"],
                execution_mode="live",
                approval_mode="auto",
                require_approval=False,
                enabled=True,
                schedule_slots=["08:23", "16:00", "08:23"],
            ),
        )
        self.assertEqual(record["execution_mode"], "dry_run")
        self.assertEqual(record["approval_mode"], "manual")
        self.assertTrue(record["require_approval"])
        self.assertFalse(record["enabled"])
        self.assertEqual([s["local_time"] for s in record["schedule_slots"]], ["08:23", "16:00"])

    def test_rejects_threads_platform(self) -> None:
        with self.assertRaises(AIProgramValidationError) as ctx:
            build_new_program_record(
                "11111111-1111-1111-1111-111111111111",
                AIProgramInput(name="اختبار", target_platforms=["threads"]),
            )
        self.assertEqual(ctx.exception.code, "invalid_platform")

    def test_require_approval_overrides_auto_mode(self) -> None:
        blocked = evaluate_publish_authorization(
            execution_mode="live",
            require_approval=True,
            approval_mode="auto",
            recorded_approval_fingerprint=None,
            payload_fingerprint="abc123",
        )
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.reason_code, "approval_required")

    def test_mismatched_fingerprint_blocks_publish(self) -> None:
        blocked = evaluate_publish_authorization(
            execution_mode="live",
            require_approval=True,
            approval_mode="auto",
            recorded_approval_fingerprint="old_fp",
            payload_fingerprint="new_fp",
        )
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.reason_code, "approval_fingerprint_mismatch")

    def test_matching_approval_allows_live_publish(self) -> None:
        allowed = evaluate_publish_authorization(
            execution_mode="live",
            require_approval=True,
            approval_mode="manual",
            recorded_approval_fingerprint="fp_ok",
            payload_fingerprint="fp_ok",
        )
        self.assertTrue(allowed.allowed)

    def test_dry_run_never_authorizes_publish(self) -> None:
        blocked = evaluate_publish_authorization(
            execution_mode="dry_run",
            require_approval=False,
            approval_mode="auto",
            recorded_approval_fingerprint="fp_ok",
            payload_fingerprint="fp_ok",
        )
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.reason_code, "dry_run_only")

    def test_schedule_slot_limit_and_validation(self) -> None:
        with self.assertRaises(AIProgramValidationError) as ctx:
            normalize_schedule_slots(["08:00", "09:00", "10:00", "11:00", "12:00", "13:00"])
        self.assertEqual(ctx.exception.code, "too_many_schedule_slots")

        with self.assertRaises(AIProgramValidationError) as ctx2:
            normalize_schedule_slots(["25:99"])
        self.assertEqual(ctx2.exception.code, "schedule_time_invalid")

    def test_topic_fingerprint_and_deduplication(self) -> None:
        fp1 = compute_topic_fingerprint("  عناوين   الطقس ", "الطقس")
        fp2 = compute_topic_fingerprint("عناوين الطقس", "الطقس")
        self.assertEqual(fp1, fp2)

        topics = [
            {"id": "t1", "status": "used", "priority": 1, "topic_fingerprint": "fp_used", "created_at": "2026-12-20"},
            {"id": "t2", "status": "new", "priority": 50, "topic_fingerprint": "fp_pub", "created_at": "2026-12-20"},
            {"id": "t3", "status": "new", "priority": 20, "topic_fingerprint": "fp_ok", "created_at": "2026-12-21"},
            {"id": "t4", "status": "postponed", "priority": 5, "topic_fingerprint": "fp_post", "created_at": "2026-12-19"},
        ]
        chosen = select_next_topic(topics, {"fp_pub"})
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["id"], "t3")

    def test_execution_idempotency_guard(self) -> None:
        seen = {"prog_1_2026-12-21T08:23"}
        self.assertFalse(can_record_execution(seen, "prog_1_2026-12-21T08:23"))
        self.assertTrue(can_record_execution(seen, "prog_1_2026-12-21T16:00"))


if __name__ == "__main__":
    unittest.main()
