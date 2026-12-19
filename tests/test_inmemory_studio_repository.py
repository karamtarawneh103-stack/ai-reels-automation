from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from control_api.studio_models import PreflightReport, StudioPostPayload
from control_api.studio_repository import InMemoryStudioRepository


def payload():
    return StudioPostPayload.model_validate({
        "master_text": "Durable content",
        "target_platforms": ["facebook", "instagram"],
        "scheduled_for": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
        "media": {
            "media_type": "none",
            "asset_id": None,
            "mime_type": None,
            "size_mb": None,
            "duration_sec": None,
            "aspect_ratio": None,
            "has_public_url": False,
            "item_count": None,
        },
        "variants": {
            "facebook": {"message": "Facebook", "post_type": "text", "link_url": None, "first_comment": None},
            "instagram": {"caption": "Instagram", "post_type": "feed", "hashtags": [], "has_cover": False},
        },
    })


def ready_report():
    return PreflightReport(
        overall_status="ready_for_dry_run",
        simulation_status="ready",
        idempotency_key="b" * 64,
        results=[],
    )


class InMemoryStudioRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryStudioRepository()
        self.owner = "owner-a"
        self.checked = datetime.now(timezone.utc)

    def save(self, content="Durable content"):
        item = payload()
        item.master_text = content
        return self.repo.save_draft(self.owner, {
            "id": "draft-legacy-123",
            "title": "Draft",
            "asset_url": None,
            "payload": item.model_dump(mode="json"),
        }), item

    def test_drafts_are_owner_scoped(self):
        self.save()
        self.assertEqual(len(self.repo.list_drafts(self.owner)), 1)
        self.assertEqual(self.repo.list_drafts("owner-b"), [])

    def test_changed_draft_supersedes_existing_active_approval(self):
        _, item = self.save()
        first = self.repo.create_approval(self.owner, "draft-legacy-123", item, ready_report(), self.checked)
        self.repo.save_draft(self.owner, {
            "id": "draft-legacy-123",
            "title": "Draft",
            "asset_url": None,
            "payload": payload().model_copy(update={"master_text": "Revised content"}).model_dump(mode="json"),
        })
        old = self.repo.get_approval(self.owner, first["id"])
        self.assertEqual(old["status"], "superseded")

    def test_approval_is_idempotent_for_same_revision(self):
        _, item = self.save()
        first = self.repo.create_approval(self.owner, "draft-legacy-123", item, ready_report(), self.checked)
        second = self.repo.create_approval(self.owner, "draft-legacy-123", item, ready_report(), self.checked)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.repo.list_approvals(self.owner)), 1)

    def test_approval_requires_fresh_preflight_and_future_schedule(self):
        _, item = self.save()
        approval = self.repo.create_approval(self.owner, "draft-legacy-123", item, ready_report(), self.checked)
        with self.assertRaisesRegex(ValueError, "fresh server-side preflight"):
            self.repo.decide_approval(self.owner, approval["id"], "approved", self.checked - timedelta(hours=1))
        approved = self.repo.decide_approval(self.owner, approval["id"], "approved", datetime.now(timezone.utc))
        self.assertEqual(approved["status"], "approved")

    def test_dry_run_completion_is_persisted_and_idempotent_replay_keeps_status(self):
        _, item = self.save()
        approval = self.repo.create_approval(self.owner, "draft-legacy-123", item, ready_report(), self.checked)
        self.repo.decide_approval(self.owner, approval["id"], "approved", datetime.now(timezone.utc))
        result = self.repo.complete_dry_run(self.owner, approval["id"], "simulation-1")
        self.assertEqual(result["status"], "dry_run_completed")
        replay = self.repo.create_approval(self.owner, "draft-legacy-123", item, ready_report(), self.checked)
        self.assertEqual(replay["status"], "dry_run_completed")

    def test_rejection_does_not_require_preflight(self):
        _, item = self.save()
        approval = self.repo.create_approval(self.owner, "draft-legacy-123", item, ready_report(), self.checked)
        rejected = self.repo.decide_approval(self.owner, approval["id"], "rejected", None, "Not ready")
        self.assertEqual(rejected["status"], "rejected")

    def test_archiving_cancels_pending_approval_and_preserves_history(self):
        _, item = self.save()
        approval = self.repo.create_approval(self.owner, "draft-legacy-123", item, ready_report(), self.checked)
        self.assertTrue(self.repo.archive_draft(self.owner, "draft-legacy-123"))
        self.assertEqual(self.repo.get_approval(self.owner, approval["id"])["status"], "cancelled")
        self.assertEqual(self.repo.list_drafts(self.owner), [])
        self.assertTrue(any(event["event_type"] == "draft_archived" for event in self.repo.list_events(self.owner)))

    def test_schedule_defaults_and_dry_run_only(self):
        result = self.repo.save_schedule({
            "p_owner_user_id": self.owner,
            "p_target_key": "facebook_news_generate",
            "p_enabled": False,
            "p_execution_mode": "dry_run",
            "p_require_approval": True,
            "p_timezone": "Asia/Amman",
            "p_schedule_slots": [],
            "p_cron_expressions_utc": [],
            "p_next_run_at": None,
        })
        self.assertFalse(result["enabled"])
        self.assertEqual(result["execution_mode"], "dry_run")
        self.assertEqual(self.repo.list_schedules("owner-b"), [])
        with self.assertRaisesRegex(ValueError, "Live automation"):
            self.repo.save_schedule({"p_owner_user_id": self.owner, "p_target_key": "facebook_news_generate", "p_execution_mode": "live"})

if __name__ == "__main__":
    unittest.main()
