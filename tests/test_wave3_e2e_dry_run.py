from __future__ import annotations

import io
import json
import logging
import os
import socket
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from control_api.studio_models import PreflightReport, StudioPostPayload
from control_api.studio_repository import InMemoryStudioRepository
from tests.test_facebook_news_generator import FakeSource, article
from tests.test_instagram_reels_generator import (
    FakeRenderer,
    FakeVoiceGenerator,
    FakeWikimediaClient,
)
from tests.test_publishers_mock import (
    FB_SCOPES,
    IG_SCOPES,
    FakeGraphApiClient,
    make_payload,
)
from workers.generators.facebook_news_generator import (
    FacebookNewsGenerator,
    make_facebook_news_handler,
)
from workers.generators.gemini_client import (
    GeminiCallBudget,
    GeminiClient,
    MAX_GEMINI_CALLS_PER_DAY,
)
from workers.generators.instagram_reels_generator import (
    InstagramReelsGenerator,
    make_instagram_reels_handler,
)
from workers.generators.offline_reel_scripts import OFFLINE_SCRIPT_BANK
from workers.meta_credentials import MetaCredential
from workers.publishers import build_publish_handlers
from workers.runner import (
    WorkerSafetyError,
    check_due_gate,
    run_due_targets,
    run_job,
    run_slot,
)


OWNER = "00000000-0000-4000-8000-000000000001"
AMMAN = ZoneInfo("Asia/Amman")
GENERATION_TIME = datetime(2026, 12, 19, 7, 0, tzinfo=AMMAN)
PUBLISH_TIME = datetime(2026, 12, 19, 10, 30, tzinfo=AMMAN)
MANUAL_TIME = datetime(2026, 12, 19, 17, 0, tzinfo=AMMAN)
ASSET_URL = "https://assets.example.invalid/e2e-approved-reel.mp4"
FB_TOKEN = "e2e-private-facebook-token"
IG_TOKEN = "e2e-private-instagram-token"
GEMINI_KEY = "e2e-private-gemini-key"
URL_1 = "https://www.sarayanews.com/article/91001"
URL_2 = "https://www.sarayanews.com/article/91002"
URL_3 = "https://www.sarayanews.com/article/91003"
URL_4 = "https://www.sarayanews.com/article/91004"
URL_5 = "https://www.sarayanews.com/article/91005"


class FakeGeminiResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeGeminiSession:
    def __init__(self, posts):
        self.posts = posts
        self.calls = []

    def post(self, url, *, headers, json, timeout, allow_redirects):
        self.calls.append({
            "url": url,
            "body": json,
            "timeout": timeout,
            "allow_redirects": allow_redirects,
        })
        return FakeGeminiResponse({
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "parts": [{
                        "text": json_module.dumps({"posts": self.posts}, ensure_ascii=False)
                    }]
                },
            }]
        })


# Keep the request body's JSON parameter separate from the stdlib module.
json_module = json


def save_schedule(repository, target_key, slots, now):
    repository._now = lambda: now.astimezone(timezone.utc)
    return repository.save_schedule({
        "p_owner_user_id": OWNER,
        "p_target_key": target_key,
        "p_enabled": True,
        "p_execution_mode": "dry_run",
        "p_require_approval": True,
        "p_timezone": "Asia/Amman",
        "p_schedule_slots": [{
            "local_time": slot,
            "weekdays": [now.weekday()],
        } for slot in slots],
    })


def ready_report(key_character):
    return PreflightReport(
        overall_status="ready_for_dry_run",
        simulation_status="ready",
        idempotency_key=key_character * 64,
        results=[],
    )


def create_cross_platform_approval(
    repository,
    *,
    draft_id,
    scheduled_for,
    checked_at,
    facebook_message,
    instagram_caption,
    idempotency_character,
):
    base = make_payload(scheduled_for)
    payload_data = base.model_dump(mode="json")
    payload_data["master_text"] = facebook_message
    payload_data["variants"]["facebook"]["message"] = facebook_message
    payload_data["variants"]["instagram"]["caption"] = instagram_caption
    payload = StudioPostPayload.model_validate(payload_data)
    repository._now = lambda: checked_at.astimezone(timezone.utc)
    repository.save_draft(OWNER, {
        "id": draft_id,
        "title": f"E2E {draft_id}",
        "asset_url": ASSET_URL,
        "payload": payload.model_dump(mode="json"),
    })
    approval = repository.create_approval(
        OWNER,
        draft_id,
        payload,
        ready_report(idempotency_character),
        checked_at,
        asset_url=ASSET_URL,
    )
    repository.decide_approval(OWNER, approval["id"], "approved", checked_at)
    return approval


def make_publisher_handlers(repository, graph):
    def credential_provider(platform):
        if platform == "facebook":
            return MetaCredential(
                platform="facebook",
                external_account_id="1626432154290530",
                account_name="E2E Facebook Page",
                access_token=FB_TOKEN,
                granted_scopes=FB_SCOPES,
            )
        return MetaCredential(
            platform="instagram",
            external_account_id="17841400000000000",
            account_name="E2E Instagram account",
            access_token=IG_TOKEN,
            granted_scopes=IG_SCOPES,
        )

    return build_publish_handlers(
        repository,
        OWNER,
        credential_provider=credential_provider,
        allowed_owner_ids=(OWNER,),
        graph_client=graph,
    )


class Wave3EndToEndDryRunTests(unittest.TestCase):
    def test_generation_approval_normal_publish_manual_override_and_safety_guards(self):
        repository = InMemoryStudioRepository()
        repository._now = lambda: GENERATION_TIME.astimezone(timezone.utc)

        # One historical Facebook topic and one existing Studio draft prove both
        # deduplication paths before the three fresh news items reach Gemini.
        repository._content_history = [{
            "owner_user_id": OWNER,
            "topic": "الخبر الأول",
            "angle": "الخبر الأول",
            "script_text": "سياق سابق",
            "created_at": "2026-12-18T10:00:00+03:00",
        }, {
            "owner_user_id": OWNER,
            "topic": OFFLINE_SCRIPT_BANK[0]["topic"],
            "angle": OFFLINE_SCRIPT_BANK[0]["topic"],
            "script_text": OFFLINE_SCRIPT_BANK[0]["narration"],
            "created_at": "2026-12-18T11:00:00+03:00",
        }]
        repository.save_draft(OWNER, {
            "id": "prior-facebook-draft-e2e",
            "title": "خبر سابق",
            "payload": {
                "master_text": "نص منشور سابق",
                "target_platforms": ["facebook"],
                "scheduled_for": "2026-12-19T08:00:00+03:00",
                "media": {"media_type": "none", "has_public_url": False},
                "variants": {
                    "facebook": {
                        "message": "خبر سابق",
                        "post_type": "text",
                        "link_url": URL_2,
                    }
                },
            },
        })

        # Owner schedules: generation at 07:00; publication slots are persisted
        # once and then consumed by both generators and the publishing runner.
        save_schedule(repository, "facebook_news_generate", ["07:00"], GENERATION_TIME)
        save_schedule(repository, "instagram_reels_generate", ["07:00"], GENERATION_TIME)
        save_schedule(
            repository,
            "facebook_news_publish",
            ["10:30", "13:45", "19:00", "20:00"],
            GENERATION_TIME,
        )
        save_schedule(
            repository,
            "instagram_reels_publish",
            ["10:30", "13:45", "17:20"],
            GENERATION_TIME,
        )

        source = FakeSource([
            article("الخبر الأول", URL_1),
            article("الخبر الثاني", URL_2),
            article("الخبر الثالث", URL_3),
            article("الخبر الرابع", URL_4),
            article("الخبر الخامس", URL_5),
        ])
        gemini_session = FakeGeminiSession([
            {
                "title": "عنوان الخبر الثالث",
                "hook": "الخبر الثالث حديث اليوم في الأردن",
                "message": "اليوم وأنا أتابع الخبر الثالث حسيت إنه كل واحد فينا عنده تعليق سريع عليه، والتفاصيل كلها واضحة ومباشرة من المصدر دون أي مبالغة. شو رأيكم بالخبر الثالث؟",
                "closing_question": "شو رأيكم بالخبر الثالث؟",
                "tone": "funny",
                "style": "خبر بتعليق طريف",
                "hashtags": ["الخبر_الثالث", "الأردن", "أخبار"],
                "source_url": URL_3,
            },
            {
                "title": "عنوان الخبر الرابع",
                "hook": "سؤال اليوم عن الخبر الرابع",
                "message": "الخبر الرابع فتح نقاش مهم بين الناس اليوم حول الأثر اليومي لهذا الموضوع وبحسب الوقائع الواردة في المصدر فقط. إنتوا مع ولا ضد هذا التوجه؟",
                "closing_question": "إنتوا مع ولا ضد هذا التوجه؟",
                "tone": "funny",
                "style": "سؤال اليوم عن الترند",
                "hashtags": ["الخبر_الرابع", "الأردن", "سؤال_اليوم"],
                "source_url": URL_4,
            },
            {
                "title": "عنوان الخبر الخامس",
                "hook": "معلومة سريعة من الخبر الخامس",
                "message": "معلومة مفيدة ومختصرة من تفاصيل الخبر الخامس بتوضح الصورة الكاملة بلغة سهلة وواضحة ومبنية على ما جاء في المصدر فقط. هل كانت هذه المعلومة جديدة عليكم؟",
                "closing_question": "هل كانت هذه المعلومة جديدة عليكم؟",
                "tone": "serious",
                "style": "معلومة مفيدة قصيرة",
                "hashtags": ["الخبر_الخامس", "الأردن", "معلومة"],
                "source_url": URL_5,
            },
        ])
        gemini_budget = GeminiCallBudget(repository, now=GENERATION_TIME)
        gemini = GeminiClient(
            api_key=GEMINI_KEY,
            model="gemini-3.8-flash",
            session=gemini_session,
            budget=gemini_budget,
        )
        facebook_generator = FacebookNewsGenerator(
            repository=repository,
            gemini_client=gemini,
            source_fetcher=source,
        )

        workdir_root = tempfile.TemporaryDirectory(prefix="ht-studio-wave3e-")
        self.addCleanup(workdir_root.cleanup)
        wikimedia = FakeWikimediaClient()
        voice = FakeVoiceGenerator()
        renderer = FakeRenderer()
        instagram_generator = InstagramReelsGenerator(
            repository=repository,
            wikimedia_client=wikimedia,
            voice_generator=voice,
            renderer=renderer,
            workdir_root=workdir_root.name,
        )
        generation_handlers = {
            "facebook_news_generate": make_facebook_news_handler(facebook_generator, OWNER),
            "instagram_reels_generate": make_instagram_reels_handler(instagram_generator, OWNER),
        }

        log_stream = io.StringIO()
        log_handler = logging.StreamHandler(log_stream)
        root_logger = logging.getLogger()
        root_logger.addHandler(log_handler)
        original_level = root_logger.level
        root_logger.setLevel(logging.DEBUG)
        try:
            with patch("socket.socket", side_effect=AssertionError("network forbidden")):
                with patch(
                    "workers.runner.shutil.which",
                    side_effect=lambda name: f"/mock/{name}",
                ):
                    generation_results = run_slot(
                        repository,
                        OWNER,
                        "07:00",
                        GENERATION_TIME.date(),
                        GENERATION_TIME,
                        generation_handlers,
                        allowed_owner_ids=(OWNER,),
                        automation_enabled=True,
                        now=GENERATION_TIME,
                    )
        finally:
            root_logger.removeHandler(log_handler)
            root_logger.setLevel(original_level)

        self.assertEqual(len(generation_results), 2)
        self.assertTrue(all(item["status"] == "dry_run_completed" for item in generation_results))
        self.assertEqual(len(gemini_session.calls), 1)
        self.assertEqual(MAX_GEMINI_CALLS_PER_DAY, 10)
        facebook_generation_jobs = [
            row for row in repository.list_publish_jobs(OWNER)
            if row.get("target_key") == "facebook_news_generate"
            and row.get("attempts") == 1
        ]
        self.assertEqual(len(facebook_generation_jobs), 1)
        self.assertEqual(source.calls, [12])

        drafts = repository.list_drafts(OWNER)
        facebook_drafts = [row for row in drafts if str(row["id"]).startswith("fb-news-")]
        instagram_drafts = [row for row in drafts if str(row["id"]).startswith("ig-reel-")]
        self.assertEqual(len(facebook_drafts), 3)
        self.assertEqual(len(instagram_drafts), 3)
        self.assertEqual(
            {row["payload"]["variants"]["facebook"]["link_url"] for row in facebook_drafts},
            {URL_3, URL_4, URL_5},
        )
        self.assertEqual(len(wikimedia.search_calls), 15)
        self.assertEqual(len(wikimedia.download_calls), 15)
        self.assertEqual(len(renderer.calls), 3)
        workdirs = [Path(item["workdir"]) for item in renderer.calls]
        self.assertEqual(len({str(path) for path in workdirs}), 3)
        for workdir in workdirs:
            manifest_path = workdir / "manifest.json"
            attribution_path = workdir / "attribution.json"
            self.assertTrue(manifest_path.is_file())
            self.assertTrue(attribution_path.is_file())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            attribution = json.loads(attribution_path.read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["assets"]), 5)
            self.assertTrue(all(item["license_short_name"] == "CC BY 4.0" for item in attribution))
            self.assertTrue(all("Example Author" in item["attribution"] for item in attribution))

        # A single approved snapshot creates one Facebook and one Instagram job.
        first_fb_copy = facebook_drafts[0]["payload"]["variants"]["facebook"]["message"]
        first_ig_caption = instagram_drafts[0]["payload"]["variants"]["instagram"]["caption"]
        approval_one = create_cross_platform_approval(
            repository,
            draft_id="e2e-cross-platform-normal",
            scheduled_for=PUBLISH_TIME,
            checked_at=datetime(2026, 12, 19, 7, 5, tzinfo=AMMAN),
            facebook_message=first_fb_copy,
            instagram_caption=first_ig_caption,
            idempotency_character="a",
        )
        graph = FakeGraphApiClient()
        publisher_handlers = make_publisher_handlers(repository, graph)
        publisher_original_level = root_logger.level
        root_logger.addHandler(log_handler)
        root_logger.setLevel(logging.DEBUG)
        self.addCleanup(root_logger.removeHandler, log_handler)
        self.addCleanup(root_logger.setLevel, publisher_original_level)

        # Complete Facebook first: approval must remain approved while Instagram
        # is still queued. Only the second platform completion closes the approval.
        repository._now = lambda: PUBLISH_TIME.astimezone(timezone.utc)
        with patch("socket.socket", side_effect=AssertionError("network forbidden")):
            facebook_publish_result = run_slot(
                repository,
                OWNER,
                "10:30",
                PUBLISH_TIME.date(),
                PUBLISH_TIME,
                publisher_handlers,
                allowed_owner_ids=(OWNER,),
                automation_enabled=True,
                now=PUBLISH_TIME,
                target_key="facebook_news_publish",
            )
        self.assertEqual(facebook_publish_result[0]["status"], "dry_run_completed")
        self.assertEqual(repository.get_approval(OWNER, approval_one["id"])["status"], "approved")

        with patch("socket.socket", side_effect=AssertionError("network forbidden")):
            instagram_publish_result = run_slot(
                repository,
                OWNER,
                "10:30",
                PUBLISH_TIME.date(),
                PUBLISH_TIME,
                publisher_handlers,
                allowed_owner_ids=(OWNER,),
                automation_enabled=True,
                now=PUBLISH_TIME,
                target_key="instagram_reels_publish",
            )
        self.assertEqual(instagram_publish_result[0]["status"], "dry_run_completed")
        self.assertEqual(
            repository.get_approval(OWNER, approval_one["id"])["status"],
            "dry_run_completed",
        )

        # Create a second approval for 13:45, then exercise the explicit manual
        # window override. It must process existing approved jobs directly and
        # must never call enqueue_scheduled_job.
        approval_two = create_cross_platform_approval(
            repository,
            draft_id="e2e-cross-platform-manual",
            scheduled_for=datetime(2026, 12, 19, 13, 45, tzinfo=AMMAN),
            checked_at=datetime(2026, 12, 19, 10, 31, tzinfo=AMMAN),
            facebook_message=first_fb_copy + " تحديث تجريبي",
            instagram_caption=first_ig_caption + " تحديث تجريبي",
            idempotency_character="b",
        )
        repository._now = lambda: MANUAL_TIME.astimezone(timezone.utc)
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}, clear=False):
            manual_gate = check_due_gate(
                repository,
                OWNER,
                target_key="all_due",
                allow_manual_window_override=True,
                allowed_owner_ids=(OWNER,),
                now=MANUAL_TIME,
            )
            self.assertEqual(
                set(manual_gate["due_targets"]),
                {"facebook_news_publish", "instagram_reels_publish"},
            )
            with patch.object(
                repository,
                "enqueue_scheduled_job",
                side_effect=AssertionError("manual override must not enqueue"),
            ):
                with patch("socket.socket", side_effect=AssertionError("network forbidden")):
                    manual_results = run_due_targets(
                        repository,
                        OWNER,
                        publisher_handlers,
                        target_key="all_due",
                        allow_manual_window_override=True,
                        allowed_owner_ids=(OWNER,),
                        now=MANUAL_TIME,
                        gate=manual_gate,
                    )
        self.assertEqual(len(manual_results), 2)
        self.assertTrue(all(item["status"] == "dry_run_completed" for item in manual_results))
        self.assertEqual(
            repository.get_approval(OWNER, approval_two["id"])["status"],
            "dry_run_completed",
        )

        # A scheduled publish slot without an approved job is explicitly skipped.
        waiting_time = datetime(2026, 12, 19, 19, 0, tzinfo=AMMAN)
        repository._now = lambda: waiting_time.astimezone(timezone.utc)
        waiting_result = run_slot(
            repository,
            OWNER,
            "19:00",
            waiting_time.date(),
            waiting_time,
            publisher_handlers,
            allowed_owner_ids=(OWNER,),
            automation_enabled=True,
            now=waiting_time,
            target_key="facebook_news_publish",
        )
        self.assertEqual(waiting_result[0]["status"], "skipped_waiting_approval")

        # Corrupt the immutable job fingerprint: claim must fail closed and the
        # job must remain queued. LIVE must be rejected before any claim.
        stale_time = datetime(2026, 12, 19, 20, 0, tzinfo=AMMAN)
        stale_base = make_payload(stale_time)
        stale_data = stale_base.model_dump(mode="json")
        stale_data["target_platforms"] = ["facebook"]
        stale_data["variants"].pop("instagram", None)
        stale_payload = StudioPostPayload.model_validate(stale_data)
        repository._now = lambda: datetime(2026, 12, 19, 19, 5, tzinfo=AMMAN).astimezone(timezone.utc)
        repository.save_draft(OWNER, {
            "id": "e2e-stale-fingerprint-draft",
            "title": "Stale fingerprint test",
            "asset_url": ASSET_URL,
            "payload": stale_payload.model_dump(mode="json"),
        })
        stale_approval = repository.create_approval(
            OWNER,
            "e2e-stale-fingerprint-draft",
            stale_payload,
            ready_report("c"),
            datetime(2026, 12, 19, 19, 5, tzinfo=AMMAN),
            asset_url=ASSET_URL,
        )
        repository.decide_approval(
            OWNER,
            stale_approval["id"],
            "approved",
            datetime(2026, 12, 19, 19, 5, tzinfo=AMMAN),
        )
        stale_job = next(
            row for row in repository._jobs
            if row.get("approval_id") == stale_approval["id"]
        )
        stale_job["payload_fingerprint"] = "0" * 64
        repository._now = lambda: stale_time.astimezone(timezone.utc)
        stale_result = run_job(
            repository,
            OWNER,
            stale_job["id"],
            publisher_handlers,
            allowed_owner_ids=(OWNER,),
            reconcile_before_claim=False,
        )
        self.assertEqual(stale_result["status"], "not_claimed")
        self.assertEqual(stale_job["status"], "queued")
        with self.assertRaisesRegex(WorkerSafetyError, "live_execution_disabled"):
            run_job(
                repository,
                OWNER,
                stale_job["id"],
                publisher_handlers,
                execution_mode="live",
                allowed_owner_ids=(OWNER,),
                reconcile_before_claim=False,
            )

        self.assertEqual(graph.calls, [])
        self.assertFalse(hasattr(repository, "_platform_publications"))
        captured_logs = log_stream.getvalue()
        for secret in (FB_TOKEN, IG_TOKEN, GEMINI_KEY):
            self.assertNotIn(secret, captured_logs)
        self.assertNotIn(FB_TOKEN, json.dumps({
            "facebook": facebook_publish_result,
            "instagram": instagram_publish_result,
            "manual": manual_results,
        }))
        self.assertNotIn(IG_TOKEN, json.dumps(manual_results))


if __name__ == "__main__":
    unittest.main()
