from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from control_api.studio_approval_service import (
    StudioApprovalRequestError,
    can_auto_approve_approval,
    request_draft_approval,
)
from control_api.studio_models import StudioPostPayload
from control_api.studio_repository import InMemoryStudioRepository
from tests.test_facebook_news_generator import (
    URL_1,
    URL_2,
    FakeGemini,
    FakeSource,
    article,
)
from tests.test_instagram_reels_generator import (
    FakeRenderer,
    FakeVoiceGenerator,
    FakeWikimediaClient,
)
from workers.generators.facebook_news_generator import FacebookNewsGenerator
from workers.generators.instagram_reels_generator import InstagramReelsGenerator


OWNER = "00000000-0000-4000-8000-000000000001"
AMMAN = ZoneInfo("Asia/Amman")
NOW = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
FACEBOOK_PAGE_ID = "1626432154290530"
INSTAGRAM_ACCOUNT_ID = "17841403590067206"


def _meta_connections(platforms: tuple[str, ...]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    if "facebook" in platforms:
        rows.append({
            "platform": "facebook",
            "external_account_id": FACEBOOK_PAGE_ID,
            "account_name": "Approved Facebook Page",
            "connection_status": "connected",
            "granted_scopes": ["pages_manage_posts", "pages_manage_engagement"],
            "token_expires_at": None,
        })
    if "instagram" in platforms:
        rows.append({
            "platform": "instagram",
            "external_account_id": INSTAGRAM_ACCOUNT_ID,
            "account_name": "Approved Instagram Account",
            "connection_status": "connected",
            "granted_scopes": ["instagram_basic", "instagram_content_publish"],
            "token_expires_at": None,
        })
    return rows


def _save_publish_schedule(
    repo: InMemoryStudioRepository,
    target_key: str,
    times: list[str],
    *,
    execution_mode: str = "dry_run",
    approval_mode: str = "manual",
) -> dict[str, object]:
    return repo.save_schedule({
        "p_owner_user_id": OWNER,
        "p_target_key": target_key,
        "p_enabled": True,
        "p_execution_mode": execution_mode,
        "p_approval_mode": approval_mode,
        "p_require_approval": True,
        "p_timezone": "Asia/Amman",
        "p_schedule_slots": [
            {"local_time": value, "weekdays": list(range(7))}
            for value in times
        ],
    })


class ReadyInstagramRepo(InMemoryStudioRepository):
    """Test repository that attaches a ready media asset_id on saved reel drafts."""

    def save_draft(self, owner_user_id: str, draft: dict[str, object]) -> dict[str, object]:
        payload = dict(draft.get("payload") or {})
        media = dict(payload.get("media") or {})
        if media.get("media_type") == "video" and not media.get("asset_id"):
            media["asset_id"] = str(uuid4())
            payload["media"] = media
        return super().save_draft(owner_user_id, {**draft, "payload": payload})


class GeneratedDraftsApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._owner_env = patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER})
        self._owner_env.start()
        self.addCleanup(self._owner_env.stop)

    def _facebook_generator(self, repo: InMemoryStudioRepository) -> FacebookNewsGenerator:
        return FacebookNewsGenerator(
            repository=repo,
            gemini_client=FakeGemini(),
            source_fetcher=FakeSource([
                article("الخبر الأول", URL_1),
                article("الخبر الثاني", URL_2),
            ]),
        )

    def _instagram_generator(
        self,
        repo: InMemoryStudioRepository,
    ) -> InstagramReelsGenerator:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return InstagramReelsGenerator(
            repository=repo,
            wikimedia_client=FakeWikimediaClient(),
            voice_generator=FakeVoiceGenerator(),
            renderer=FakeRenderer(),
            workdir_root=temp.name,
        )

    def test_facebook_generator_manual_mode_leaves_approvals_pending(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW.astimezone(timezone.utc)
        schedule = _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30", "13:45"],
            execution_mode="dry_run",
            approval_mode="manual",
        )
        repo.list_meta_credentials = lambda owner, platforms: _meta_connections(("facebook",))
        generator = self._facebook_generator(repo)
        job = {
            "id": "job-fb-manual",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": [schedule],
        }

        result = generator.handle(OWNER, job)

        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(result["approval_errors"], [])
        self.assertNotIn("error_code", result)
        self.assertEqual(len(result["approvals"]), 2)
        self.assertTrue(all(item["status"] == "pending" for item in result["approvals"]))
        approvals = repo.list_approvals(OWNER)
        self.assertEqual(len(approvals), 2)
        self.assertTrue(all(row["status"] == "pending" for row in approvals))

    def test_facebook_generator_auto_mode_auto_approves_drafts(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW.astimezone(timezone.utc)
        schedule = _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30", "13:45"],
            execution_mode="dry_run",
            approval_mode="auto",
        )
        repo.list_meta_credentials = lambda owner, platforms: _meta_connections(("facebook",))
        generator = self._facebook_generator(repo)
        job = {
            "id": "job-fb-auto",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": [schedule],
        }

        result = generator.handle(OWNER, job)

        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(result["approval_errors"], [])
        self.assertNotIn("error_code", result)
        self.assertEqual(len(result["approvals"]), 2)
        self.assertTrue(all(item["status"] == "approved" for item in result["approvals"]))
        approvals = repo.list_approvals(OWNER)
        self.assertEqual(len(approvals), 2)
        self.assertTrue(all(row["status"] == "approved" for row in approvals))

    def test_instagram_generator_manual_and_auto_modes(self) -> None:
        for approval_mode, expected_status in (("manual", "pending"), ("auto", "approved")):
            with self.subTest(approval_mode=approval_mode):
                repo = ReadyInstagramRepo()
                repo._now = lambda: NOW.astimezone(timezone.utc)
                schedule = _save_publish_schedule(
                    repo,
                    "instagram_reels_publish",
                    ["10:30", "13:45", "17:20"],
                    execution_mode="dry_run",
                    approval_mode=approval_mode,
                )
                repo.list_meta_credentials = lambda owner, platforms: _meta_connections(("instagram",))
                generator = self._instagram_generator(repo)
                job = {
                    "id": f"job-ig-{approval_mode}",
                    "owner_user_id": OWNER,
                    "target_key": "instagram_reels_generate",
                    "attempts": 1,
                    "scheduled_for": NOW.isoformat(),
                    "_schedule_rows": [schedule],
                }

                result = generator.handle(OWNER, job)

                self.assertEqual(result["status"], "dry_run_completed")
                self.assertEqual(result["generated_count"], 3)
                self.assertEqual(result["approval_errors"], [])
                self.assertNotIn("error_code", result)
                self.assertEqual(len(result["approvals"]), 3)
                self.assertTrue(all(item["status"] == expected_status for item in result["approvals"]))
                approvals = repo.list_approvals(OWNER)
                self.assertEqual(len(approvals), 3)
                self.assertTrue(all(row["status"] == expected_status for row in approvals))

    def test_approval_failure_keeps_drafts_saved_and_records_error_code(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW.astimezone(timezone.utc)
        schedule = _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30", "13:45"],
            execution_mode="dry_run",
            approval_mode="auto",
        )
        # Disconnected account causes preflight to block approval creation.
        repo.list_meta_credentials = lambda owner, platforms: []
        generator = self._facebook_generator(repo)
        job = {
            "id": "job-fb-preflight-fail",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": [schedule],
        }

        result = generator.handle(OWNER, job)

        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(len(repo.list_drafts(OWNER)), 2)
        self.assertEqual(repo.list_approvals(OWNER), [])
        self.assertEqual(result["approvals"], [])
        self.assertEqual(len(result["approval_errors"]), 2)
        self.assertEqual(result["error_code"], "approval_preflight_blocked")

    def test_repository_create_approval_exception_keeps_drafts_saved_and_records_error(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW.astimezone(timezone.utc)
        schedule = _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30", "13:45"],
            execution_mode="dry_run",
            approval_mode="manual",
        )
        repo.list_meta_credentials = lambda owner, platforms: _meta_connections(("facebook",))
        repo.create_approval = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("db_down"))
        generator = self._facebook_generator(repo)
        job = {
            "id": "job-fb-create-fail",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": [schedule],
        }

        result = generator.handle(OWNER, job)

        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(len(repo.list_drafts(OWNER)), 2)
        self.assertEqual(result["approvals"], [])
        self.assertEqual(len(result["approval_errors"]), 2)
        self.assertEqual(result["error_code"], "approval_request_failed")

    def test_can_auto_approve_conditions_match_policy(self) -> None:
        valid_fb = {
            "owner_user_id": OWNER,
            "target_key": "facebook_news_publish",
            "enabled": True,
            "execution_mode": "live",
            "approval_mode": "auto",
            "require_approval": True,
        }
        valid_ig = {
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_publish",
            "enabled": True,
            "execution_mode": "live",
            "approval_mode": "auto",
            "require_approval": True,
        }
        self.assertTrue(can_auto_approve_approval(OWNER, ["facebook"], [valid_fb]))
        self.assertTrue(can_auto_approve_approval(OWNER, ["facebook", "instagram"], [valid_fb, valid_ig]))
        self.assertFalse(can_auto_approve_approval(OWNER, ["facebook"], [{**valid_fb, "approval_mode": "manual"}]))
        self.assertFalse(can_auto_approve_approval(OWNER, ["facebook"], [{**valid_fb, "enabled": False}]))
        self.assertFalse(can_auto_approve_approval(OWNER, ["facebook"], [{**valid_fb, "require_approval": False}]))
        self.assertFalse(can_auto_approve_approval(OWNER, ["youtube"], [valid_fb]))
        self.assertFalse(
            can_auto_approve_approval(
                OWNER,
                ["facebook", "instagram"],
                [valid_fb, {**valid_ig, "execution_mode": "dry_run"}],
            )
        )

    def test_shared_request_draft_approval_rejects_unscheduled_payload(self) -> None:
        repo = InMemoryStudioRepository()
        payload = StudioPostPayload.model_validate({
            "master_text": "نص تجريبي",
            "target_platforms": ["facebook"],
            "scheduled_for": None,
            "media": {"media_type": "none", "has_public_url": False},
            "variants": {"facebook": {"message": "نص تجريبي", "post_type": "text"}},
        })
        with self.assertRaises(StudioApprovalRequestError) as caught:
            request_draft_approval(
                repo,
                OWNER,
                "draft-no-schedule",
                payload,
                _meta_connections(("facebook",)),
            )
        self.assertEqual(caught.exception.error_code, "approval_schedule_missing")


if __name__ == "__main__":
    unittest.main()
