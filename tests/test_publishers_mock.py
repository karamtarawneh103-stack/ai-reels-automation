from __future__ import annotations

import socket
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from control_api.studio_models import PreflightReport, StudioPostPayload
from control_api.studio_repository import InMemoryStudioRepository
from workers.meta_credentials import MetaCredential
from workers.publishers import (
    FacebookPublisher,
    InstagramPublisher,
    build_publish_handlers,
)
from workers.publishers.common import (
    GraphApiError,
    PublisherError,
    classify_graph_error,
    run_mock_graph_workflow,
    validate_publish_snapshot,
)
from workers.runner import run_job, run_slot


OWNER = "00000000-0000-4000-8000-000000000001"
PAGE_ID = "1626432154290530"
FB_SCOPES = frozenset({"pages_manage_posts", "pages_manage_engagement"})
IG_SCOPES = frozenset({"instagram_basic", "instagram_content_publish"})


def make_payload(scheduled_for: datetime) -> StudioPostPayload:
    asset_id = uuid4()
    return StudioPostPayload.model_validate({
        "master_text": "Approved Arabic news item",
        "target_platforms": ["facebook", "instagram"],
        "scheduled_for": scheduled_for.isoformat(),
        "media": {
            "media_type": "video",
            "mime_type": "video/mp4",
            "size_mb": 8.5,
            "duration_sec": 24,
            "aspect_ratio": 9 / 16,
            "has_public_url": True,
            "asset_id": str(asset_id),
        },
        "variants": {
            "facebook": {
                "message": "Facebook approved copy",
                "post_type": "video",
                "link_url": None,
                "first_comment": "https://news.example/story/1",
            },
            "instagram": {
                "caption": "Instagram approved caption #news",
                "post_type": "reel",
                "hashtags": ["news"],
                "has_cover": False,
            },
        },
    })


def ready_report() -> PreflightReport:
    return PreflightReport(
        overall_status="ready_for_dry_run",
        simulation_status="ready",
        idempotency_key="a" * 64,
        results=[],
    )


class FakeGraphApiClient:
    mock_only = True

    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def request(self, method, path, params):
        self.calls.append((method, path, dict(params)))
        if self.responses:
            response = self.responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            return response
        return {}


class PublisherFixture(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryStudioRepository()
        self.owner = OWNER
        self.now = datetime.now(timezone.utc)
        self.scheduled = self.now + timedelta(days=2)
        self.payload = make_payload(self.scheduled)
        self.repo.save_draft(self.owner, {
            "id": "draft-wave3c-001",
            "title": "Approved draft",
            "asset_url": "https://assets.example.invalid/reel.mp4",
            "payload": self.payload.model_dump(mode="json"),
        })
        approval = self.repo.create_approval(
            self.owner,
            "draft-wave3c-001",
            self.payload,
            ready_report(),
            self.now,
            asset_url="https://assets.example.invalid/reel.mp4",
        )
        self.approval_id = approval["id"]
        self.repo.decide_approval(
            self.owner, self.approval_id, "approved", self.now
        )
        self.jobs = {
            job["platform"]: dict(job)
            for job in self.repo._jobs
            if job.get("approval_id") == self.approval_id
        }
        for job in self.jobs.values():
            job["status"] = "publishing"
        self.repo._now = lambda: self.scheduled.astimezone(timezone.utc) + timedelta(seconds=2)

    def credential(self, platform):
        if platform == "facebook":
            return MetaCredential(
                platform="facebook",
                external_account_id=PAGE_ID,
                account_name="Approved Facebook Page",
                access_token="secret-facebook-token",
                granted_scopes=FB_SCOPES,
            )
        return MetaCredential(
            platform="instagram",
            external_account_id="17841400000000000",
            account_name="Approved Instagram account",
            access_token="secret-instagram-token",
            granted_scopes=IG_SCOPES,
        )

    def handlers(self, graph_client=None):
        return build_publish_handlers(
            self.repo,
            self.owner,
            credential_provider=self.credential,
            allowed_owner_ids=(self.owner,),
            graph_client=graph_client,
        )


class PublishSnapshotTests(PublisherFixture):
    def test_valid_snapshots_are_bound_to_approved_platform_jobs(self):
        for platform in ("facebook", "instagram"):
            snapshot = validate_publish_snapshot(self.jobs[platform], self.owner, platform)
            self.assertEqual(snapshot["platform"], platform)
            self.assertEqual(snapshot["approval_id"], self.approval_id)
            self.assertEqual(snapshot["draft_id"], "draft-wave3c-001")

    def test_snapshot_rejects_wrong_owner_target_platform_and_fingerprint(self):
        fb = self.jobs["facebook"]
        with self.assertRaisesRegex(PublisherError, "owner_mismatch"):
            validate_publish_snapshot(fb, "11111111-1111-4111-8111-111111111111", "facebook")
        wrong_target = dict(fb)
        wrong_target["target_key"] = "instagram_reels_publish"
        with self.assertRaisesRegex(PublisherError, "publish_target_mismatch"):
            validate_publish_snapshot(wrong_target, self.owner, "facebook")
        bad_fingerprint = dict(fb)
        bad_fingerprint["payload"] = dict(fb["payload"], payload_fingerprint="0" * 64)
        with self.assertRaisesRegex(PublisherError, "publish_snapshot_fingerprint_mismatch"):
            validate_publish_snapshot(bad_fingerprint, self.owner, "facebook")

    def test_snapshot_rejects_youtube_and_live_execution(self):
        with self.assertRaisesRegex(PublisherError, "unsupported_platform"):
            validate_publish_snapshot(self.jobs["facebook"], self.owner, "youtube")
        live_job = dict(self.jobs["facebook"], execution_mode="live")
        with self.assertRaisesRegex(PublisherError, "publish_execution_mode_mismatch"):
            validate_publish_snapshot(live_job, self.owner, "facebook")


class DryRunPublisherTests(PublisherFixture):
    def test_facebook_dry_run_has_zero_http_and_redacts_token(self):
        graph = FakeGraphApiClient()
        handlers = self.handlers(graph)
        with patch("socket.socket", side_effect=AssertionError("network forbidden")):
            result = run_job(
                self.repo, self.owner, self.jobs["facebook"]["id"], handlers,
                allowed_owner_ids=(self.owner,), reconcile_before_claim=False,
            )
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(graph.calls, [])
        credential = self.credential("facebook")
        self.assertNotIn("secret-facebook-token", repr(credential))
        self.assertNotIn("secret-facebook-token", str(credential))
        self.assertFalse(hasattr(self.repo, "platform_publications"))

    def test_instagram_dry_run_has_zero_http_and_redacts_token(self):
        graph = FakeGraphApiClient()
        handlers = self.handlers(graph)
        with patch("socket.socket", side_effect=AssertionError("network forbidden")):
            result = run_job(
                self.repo, self.owner, self.jobs["instagram"]["id"], handlers,
                allowed_owner_ids=(self.owner,), reconcile_before_claim=False,
            )
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(graph.calls, [])
        credential = self.credential("instagram")
        self.assertNotIn("secret-instagram-token", repr(credential))
        self.assertNotIn("secret-instagram-token", str(credential))
        self.assertFalse(hasattr(self.repo, "platform_publications"))

    def test_facebook_dry_run_plan_does_not_echo_post_or_comment_text(self):
        handlers = self.handlers(FakeGraphApiClient())
        result = handlers["facebook_news_publish"](self.jobs["facebook"])
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertNotIn("Facebook approved copy", repr(result))
        self.assertNotIn("https://news.example/story/1", repr(result))

    def test_live_mode_requires_an_explicit_live_graph_client_before_credential_lookup(self):
        called = []
        def forbidden_credential_lookup():
            called.append(True)
            raise AssertionError("credential lookup must not happen without a live graph client")
        with self.assertRaisesRegex(PublisherError, "live_graph_client_required"):
            FacebookPublisher(
                forbidden_credential_lookup,
                execution_mode="live",
            )
        self.assertEqual(called, [])

    def test_missing_page_scope_or_wrong_page_fails_permanently(self):
        bad_credential = MetaCredential(
            platform="facebook",
            external_account_id="999999999999",
            account_name="Wrong page",
            access_token="never-log-this",
            granted_scopes=frozenset({"pages_manage_posts"}),
        )
        import copy
        job_with_expected = copy.deepcopy(self.jobs["facebook"])
        job_with_expected["payload"]["draft_snapshot"]["variants"]["facebook"]["facebook_page_id"] = PAGE_ID
        publisher = FacebookPublisher(lambda: bad_credential)
        with self.assertRaisesRegex(PublisherError, "facebook_page_mismatch"):
            publisher.handle(job_with_expected, self.owner)

    def test_instagram_requires_reel_video_and_publish_scopes(self):
        bad_credential = MetaCredential(
            platform="instagram",
            external_account_id="17841400000000000",
            account_name="Instagram",
            access_token="never-log-this",
            granted_scopes=frozenset({"instagram_basic"}),
        )
        publisher = InstagramPublisher(lambda: bad_credential)
        with self.assertRaisesRegex(PublisherError, "instagram_publish_permission_missing"):
            publisher.handle(self.jobs["instagram"], self.owner)

    def test_runner_maps_permanent_and_retryable_publisher_errors(self):
        def provider(platform):
            if platform == "facebook":
                raise PublisherError("meta_http_403", retryable=False)
            raise PublisherError("meta_http_503", retryable=True)

        handlers = build_publish_handlers(
            self.repo,
            self.owner,
            credential_provider=provider,
            allowed_owner_ids=(self.owner,),
        )
        permanent = run_job(
            self.repo, self.owner, self.jobs["facebook"]["id"], handlers,
            allowed_owner_ids=(self.owner,), reconcile_before_claim=False,
        )
        retryable = run_job(
            self.repo, self.owner, self.jobs["instagram"]["id"], handlers,
            allowed_owner_ids=(self.owner,), reconcile_before_claim=False,
        )
        self.assertEqual((permanent["status"], permanent["error_code"]), ("failed_permanent", "meta_http_403"))
        self.assertEqual((retryable["status"], retryable["error_code"]), ("failed_retryable", "meta_http_503"))
        self.assertNotIn("secret", repr(permanent))
        self.assertNotIn("secret", repr(retryable))


class MockGraphWorkflowTests(unittest.TestCase):
    def test_facebook_mock_flow_creates_post_comment_and_readback(self):
        client = FakeGraphApiClient([
            {"id": "fb-post-1"},
            {"id": "fb-comment-1"},
            {"id": "fb-post-1", "page_id": PAGE_ID, "permalink_url": "https://facebook.example/post/1"},
        ])
        result = run_mock_graph_workflow(client, "facebook", {
            "platform": "facebook",
            "target_key": "facebook_news_publish",
            "page_id": PAGE_ID,
            "post_type": "video",
            "message": "Approved message",
            "first_comment_required": True,
            "first_comment_text": "https://news.example/story/1",
        })
        self.assertEqual(result["status"], "mock_verified")
        self.assertEqual([call[1] for call in client.calls], [
            f"/{PAGE_ID}/videos",
            "/fb-post-1/comments",
            "/fb-post-1",
        ])

    def test_instagram_mock_flow_creates_polls_publishes_and_reads_back(self):
        client = FakeGraphApiClient([
            {"id": "ig-container-1"},
            {"status_code": "IN_PROGRESS"},
            {"status_code": "FINISHED"},
            {"id": "ig-media-1"},
            {"id": "ig-media-1", "media_type": "REELS", "permalink": "https://instagram.example/reel/1"},
        ])
        result = run_mock_graph_workflow(client, "instagram", {
            "platform": "instagram",
            "target_key": "instagram_reels_publish",
            "container_type": "REELS",
            "instagram_account_id": "17841400000000000",
            "caption": "Approved caption",
            "video_url": "https://assets.example.invalid/video.mp4",
        })
        self.assertEqual(result["status"], "mock_verified")
        self.assertEqual([call[1] for call in client.calls], [
            "/17841400000000000/media",
            "/ig-container-1",
            "/ig-container-1",
            "/17841400000000000/media_publish",
            "/ig-media-1",
        ])

    def test_graph_4xx_is_permanent_and_5xx_is_retryable(self):
        fb_plan = {
            "platform": "facebook", "target_key": "facebook_news_publish",
            "page_id": PAGE_ID, "post_type": "text",
        }
        forbidden = run_mock_graph_workflow(
            FakeGraphApiClient([GraphApiError(403)]), "facebook", fb_plan,
        )
        unavailable = run_mock_graph_workflow(
            FakeGraphApiClient([GraphApiError(503)]), "facebook", fb_plan,
        )
        self.assertEqual((forbidden["status"], forbidden["error_code"]), ("failed_permanent", "meta_http_403"))
        self.assertEqual((unavailable["status"], unavailable["error_code"]), ("failed_retryable", "meta_http_503"))

    def test_instagram_timeout_and_readback_failure_are_classified(self):
        ig_plan = {
            "platform": "instagram", "target_key": "instagram_reels_publish",
            "container_type": "REELS", "instagram_account_id": "17841400000000000",
        }
        timeout_client = FakeGraphApiClient([
            {"id": "container"},
            {"status_code": "IN_PROGRESS"},
            {"status_code": "IN_PROGRESS"},
            {"status_code": "IN_PROGRESS"},
            {"status_code": "IN_PROGRESS"},
            {"status_code": "IN_PROGRESS"},
        ])
        timeout = run_mock_graph_workflow(timeout_client, "instagram", ig_plan)
        self.assertEqual((timeout["status"], timeout["error_code"]), ("failed_retryable", "meta_network_error"))

        readback_client = FakeGraphApiClient([
            {"id": "container"},
            {"status_code": "FINISHED"},
            {"id": "published"},
            {"id": "different"},
        ])
        readback = run_mock_graph_workflow(readback_client, "instagram", ig_plan)
        self.assertEqual((readback["status"], readback["error_code"]), ("failed_permanent", "instagram_publish_succeeded_readback_failed"))

    def test_instagram_container_error_is_permanent_and_poll_limit_is_bounded(self):
        ig_plan = {
            "platform": "instagram", "target_key": "instagram_reels_publish",
            "container_type": "REELS", "instagram_account_id": "17841400000000000",
        }
        failed_container = FakeGraphApiClient([
            {"id": "container"},
            {"status_code": "ERROR"},
        ])
        failed = run_mock_graph_workflow(failed_container, "instagram", ig_plan)
        self.assertEqual((failed["status"], failed["error_code"]), ("failed_permanent", "meta_http_400"))
        with self.assertRaisesRegex(PublisherError, "invalid_poll_limit"):
            run_mock_graph_workflow(
                FakeGraphApiClient(), "instagram", ig_plan, max_poll_attempts=6,
            )

    def test_mock_workflow_rejects_non_mock_client_and_secret_params(self):
        class NotMock:
            def request(self, method, path, params):
                raise AssertionError("must not call non-mock client")
        with self.assertRaisesRegex(PublisherError, "mock_graph_client_required"):
            run_mock_graph_workflow(NotMock(), "facebook", {
                "platform": "facebook", "target_key": "facebook_news_publish",
                "page_id": PAGE_ID, "post_type": "text",
            })
        with self.assertRaisesRegex(PublisherError, "graph_credential_parameter_blocked"):
            run_mock_graph_workflow(
                FakeGraphApiClient(), "facebook", {
                    "platform": "facebook", "target_key": "facebook_news_publish",
                    "page_id": PAGE_ID, "post_type": "text",
                    "access_token": "secret-token",
                },
            )

    def test_post_followup_failures_never_retry_the_primary_publish(self):
        facebook = run_mock_graph_workflow(
            FakeGraphApiClient([
                {"id": "fb-post-created"},
                RuntimeError("Bearer access_token=mock-facebook-secret"),
            ]),
            "facebook",
            {
                "platform": "facebook",
                "target_key": "facebook_news_publish",
                "page_id": PAGE_ID,
                "post_type": "video",
                "first_comment_required": True,
                "first_comment_text": "https://news.example/story/1",
            },
        )
        self.assertEqual(
            (facebook["status"], facebook["error_code"]),
            ("failed_permanent", "facebook_post_created_followup_failed"),
        )
        self.assertNotIn("mock-facebook-secret", repr(facebook))

        instagram = run_mock_graph_workflow(
            FakeGraphApiClient([
                {"id": "ig-container"},
                {"status_code": "FINISHED"},
                {"id": "ig-published"},
                GraphApiError(503),
            ]),
            "instagram",
            {
                "platform": "instagram",
                "target_key": "instagram_reels_publish",
                "container_type": "REELS",
                "instagram_account_id": "17841400000000000",
            },
        )
        self.assertEqual(
            (instagram["status"], instagram["error_code"]),
            ("failed_permanent", "instagram_publish_succeeded_readback_failed"),
        )
        self.assertNotIn("mock-facebook-secret", repr(instagram))

    def test_error_classification_never_includes_raw_provider_body(self):
        error = GraphApiError(403)
        status, code = classify_graph_error(error)
        self.assertEqual((status, code), ("failed_permanent", "meta_http_403"))
        self.assertNotIn("secret-token", str(error))
        self.assertEqual(classify_graph_error(TimeoutError("secret-token")), (
            "failed_retryable", "meta_network_error"
        ))


class DurablePublisherLifecycleTests(PublisherFixture):
    def test_facebook_then_instagram_completes_approval_only_after_both(self):
        handlers = self.handlers(FakeGraphApiClient())
        for platform in ("facebook", "instagram"):
            result = run_job(
                self.repo,
                self.owner,
                self.jobs[platform]["id"],
                handlers,
                allowed_owner_ids=(self.owner,),
                reconcile_before_claim=False,
            )
            self.assertEqual(result["status"], "dry_run_completed")
            approval_status = self.repo.get_approval(self.owner, self.approval_id)["status"]
            self.assertEqual(
                approval_status,
                "approved" if platform == "facebook" else "dry_run_completed",
            )
        self.assertFalse(hasattr(self.repo, "platform_publications"))

    def test_publish_slot_without_approval_is_skipped_waiting_approval(self):
        local_now = datetime(2026, 12, 19, 11, 30, tzinfo=ZoneInfo("Asia/Amman"))
        repo = InMemoryStudioRepository()
        repo._now = lambda: local_now.astimezone(timezone.utc)
        schedule = repo.save_schedule({
            "p_owner_user_id": self.owner,
            "p_target_key": "facebook_news_publish",
            "p_enabled": True,
            "p_execution_mode": "dry_run",
            "p_require_approval": True,
            "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{"local_time": "11:30", "weekdays": [local_now.weekday()]}],
        })
        handlers = build_publish_handlers(
            repo,
            self.owner,
            credential_provider=lambda _platform: self.fail("must not load credentials"),
            allowed_owner_ids=(self.owner,),
        )
        results = run_slot(
            repo,
            self.owner,
            "11:30",
            local_now.date(),
            local_now,
            handlers,
            allowed_owner_ids=(self.owner,),
            automation_enabled=True,
            now=local_now,
            ffmpeg_available=True,
        )
        self.assertEqual(results[0]["status"], "skipped_waiting_approval")
        self.assertEqual(repo._jobs, [])
        self.assertFalse(hasattr(repo, "platform_publications"))


if __name__ == "__main__":
    unittest.main()
