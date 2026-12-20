import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from pydantic import ValidationError

from fastapi.testclient import TestClient

from control_api.main import app, get_authenticated_context
from control_api.preflight import (
    FACEBOOK_PAGE_ID,
    build_platform_capabilities,
    evaluate_studio_preflight,
)
from control_api.studio_models import StudioPostPayload


class FakeQuery:
    def __init__(self, rows):
        self.rows = rows
        self.selected_fields = ""
        self.filters = []

    def select(self, fields):
        self.selected_fields = fields
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def in_(self, key, values):
        self.filters.append((key, tuple(values)))
        return self

    def order(self, key, desc=False):
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows)


class FakeSupabase:
    def __init__(self, rows):
        self.query = FakeQuery(rows)

    def table(self, name):
        assert name == "platform_connections"
        return self.query


def connected_rows():
    return [
        {
            "platform": "youtube",
            "external_account_id": "UC-real-channel",
            "account_name": "Real YouTube Channel",
            "connection_status": "connected",
            "granted_scopes": ["https://www.googleapis.com/auth/youtube.readonly"],
            "created_at": "2026-12-01T00:00:00+00:00",
        },
        {
            "platform": "facebook",
            "external_account_id": FACEBOOK_PAGE_ID,
            "account_name": "نشمي أونلاين",
            "connection_status": "connected",
            "granted_scopes": ["pages_show_list", "pages_read_engagement"],
            "created_at": "2026-12-02T00:00:00+00:00",
        },
        {
            "platform": "instagram",
            "external_account_id": "IG-real-account",
            "account_name": "Real Instagram",
            "connection_status": "connected",
            "granted_scopes": ["instagram_basic", "pages_show_list", "pages_read_engagement"],
            "created_at": "2026-12-03T00:00:00+00:00",
        },
    ]


class StudioPreflightTests(unittest.TestCase):
    def setUp(self):
        self.rows = connected_rows()
        self.supabase = FakeSupabase(self.rows)
        self.client = TestClient(app)
        app.dependency_overrides[get_authenticated_context] = lambda: (
            SimpleNamespace(id="owner-1"),
            self.supabase,
        )

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_youtube_limits_and_missing_upload_scope_are_reported(self):
        payload = StudioPostPayload.model_validate({
            "master_text": "Description fallback",
            "target_platforms": ["youtube"],
            "media": {"media_type": "video", "mime_type": "video/mp4", "size_mb": 10},
            "variants": {
                "youtube": {
                    "title": "A valid title",
                    "tags": ["tag one", "tag two"],
                    "privacy_status": "private",
                }
            },
        })
        report = evaluate_studio_preflight(payload, self.rows)
        result = report.results[0]
        self.assertEqual(result.status.value, "blocked_needs_permission")
        self.assertEqual(result.missing_permissions, ["youtube.upload"])
        self.assertEqual(result.normalized_preview["description"], "Description fallback")
        self.assertEqual(report.persistence_mode, "browser_local_only")
        self.assertEqual(report.publishing_mode, "dry_run_only")

    def test_youtube_title_description_and_tag_limits_block_invalid_content(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["youtube"],
            "media": {"media_type": "video"},
            "variants": {
                "youtube": {
                    "title": "T" * 101,
                    "description": "D" * 5001,
                    "tags": ["x" * 300, "y" * 201],
                }
            },
        })
        report = evaluate_studio_preflight(payload, [
            {
                "platform": "youtube",
                "connection_status": "connected",
                "granted_scopes": ["youtube.upload"],
            }
        ])
        codes = {check.code for check in report.results[0].checks}
        self.assertIn("youtube_title_too_long", codes)
        self.assertIn("youtube_description_too_long", codes)
        self.assertIn("youtube_tags_too_long", codes)
        self.assertEqual(report.results[0].status.value, "blocked_validation_error")

    def test_composer_preflight_payload_contract_accepts_null_optionals(self):
        # Mirrors buildPreflightPayload(): only API model fields, with blank optionals normalized to null.
        payload = {
            "master_text": "",
            "target_platforms": ["facebook"],
            "scheduled_for": None,
            "media": {"media_type": "none", "has_public_url": False},
            "variants": {
                "facebook": {
                    "message": None,
                    "post_type": "text",
                    "link_url": None,
                    "first_comment": None,
                }
            },
        }
        validated = StudioPostPayload.model_validate(payload)
        self.assertEqual(validated.target_platforms[0].value, "facebook")
        self.assertIsNone(validated.scheduled_for)
        self.assertIsNone(validated.variants["facebook"].link_url)
        with self.assertRaises(ValidationError):
            StudioPostPayload.model_validate({**payload, "draft_id": "local-only"})
        all_platform_payload = {
            "master_text": "",
            "target_platforms": ["youtube", "facebook", "instagram"],
            "scheduled_for": None,
            "media": {"media_type": "video", "mime_type": "video/mp4", "has_public_url": True},
            "variants": {
                "youtube": {"title": "Title", "description": None, "tags": [], "privacy_status": "private", "is_short": False, "has_thumbnail": False},
                "facebook": {"message": None, "post_type": "video", "link_url": None, "first_comment": None},
                "instagram": {"caption": None, "post_type": "reel", "hashtags": [], "has_cover": False},
            },
        }
        self.assertEqual(len(StudioPostPayload.model_validate(all_platform_payload).target_platforms), 3)
    def test_facebook_prefers_connected_page_over_multiple_revoked_rows(self):
        payload = StudioPostPayload.model_validate({
            "master_text": "A real post body",
            "target_platforms": ["facebook"],
            "variants": {"facebook": {"post_type": "text"}},
        })
        revoked_before = [
            {"platform": "facebook", "external_account_id": FACEBOOK_PAGE_ID,
             "account_name": f"Revoked {index}", "connection_status": "revoked",
             "granted_scopes": []}
            for index in range(2)
        ]
        connected = {
            "platform": "facebook", "external_account_id": FACEBOOK_PAGE_ID,
            "account_name": "Active Page", "connection_status": "connected",
            "granted_scopes": ["pages_manage_posts"],
        }
        revoked_after = {
            "platform": "facebook", "external_account_id": FACEBOOK_PAGE_ID,
            "account_name": "Revoked after", "connection_status": "revoked",
            "granted_scopes": [],
        }
        rows = revoked_before + [connected, revoked_after]

        capabilities = build_platform_capabilities(rows)
        self.assertEqual(capabilities["platforms"]["facebook"]["connection_status"], "connected")
        self.assertEqual(capabilities["platforms"]["facebook"]["account_name"], "Active Page")

        report = evaluate_studio_preflight(payload, rows)
        result = report.results[0]
        self.assertEqual(result.connection_status, "connected")
        self.assertEqual(result.missing_permissions, [])
        self.assertNotEqual(result.status.value, "blocked_disconnected")

        self.supabase.query.rows = rows
        endpoint_capabilities = self.client.get("/api/v1/studio/capabilities")
        self.assertEqual(endpoint_capabilities.status_code, 200)
        self.assertEqual(endpoint_capabilities.json()["platforms"]["facebook"]["account_name"], "Active Page")
        endpoint_preflight = self.client.post("/api/v1/studio/preflight", json=payload.model_dump(mode="json"))
        self.assertEqual(endpoint_preflight.status_code, 200)
        endpoint_facebook = endpoint_preflight.json()["results"][0]
        self.assertEqual(endpoint_facebook["connection_status"], "connected")
        self.assertEqual(endpoint_facebook["missing_permissions"], [])
    def test_facebook_requires_post_content_and_publish_permission(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["facebook"],
            "variants": {"facebook": {"post_type": "text"}},
        })
        report = evaluate_studio_preflight(payload, self.rows)
        result = report.results[0]
        self.assertEqual(result.status.value, "blocked_validation_error")
        self.assertEqual(result.missing_permissions, ["pages_manage_posts"])
        self.assertIn("facebook_content_required", {check.code for check in result.checks})

    def test_expired_connected_token_requires_reauthorization(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["youtube"],
            "media": {"media_type": "video", "mime_type": "video/mp4", "size_mb": 12},
            "variants": {"youtube": {"title": "A valid title"}},
        })
        report = evaluate_studio_preflight(payload, [{
            "platform": "youtube",
            "connection_status": "connected",
            "granted_scopes": ["https://www.googleapis.com/auth/youtube.upload"],
            "token_expires_at": "2026-12-16T00:00:00+00:00",
        }], now=datetime(2026, 12, 17, tzinfo=timezone.utc))
        result = report.results[0]
        self.assertEqual(result.status.value, "blocked_reauthorization_required")
        self.assertEqual(result.connection_status, "reauthorization_required")
        self.assertEqual(result.missing_permissions, [])
        self.assertIn("connection_token_expired", {check.code for check in result.checks})

    def test_youtube_full_scope_uri_is_normalized(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["youtube"],
            "media": {"media_type": "video", "mime_type": "video/mp4", "size_mb": 12},
            "variants": {"youtube": {"title": "A valid title"}},
        })
        report = evaluate_studio_preflight(payload, [{
            "platform": "youtube",
            "connection_status": "connected",
            "granted_scopes": ["https://www.googleapis.com/auth/youtube.upload"],
        }])
        self.assertEqual(report.results[0].missing_permissions, [])
        self.assertEqual(report.results[0].status.value, "ready_for_dry_run")

    def test_unsafe_facebook_link_url_is_rejected(self):
        with self.assertRaises(ValidationError):
            StudioPostPayload.model_validate({
                "target_platforms": ["facebook"],
                "master_text": "Safe text",
                "variants": {"facebook": {"post_type": "text", "link_url": "javascript:alert(1)"}},
            })

    def test_facebook_requires_exact_page_id(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["facebook"],
            "master_text": "Valid Page post",
            "variants": {"facebook": {"post_type": "text"}},
        })
        for external_id in (None, "OTHER_PAGE"):
            with self.subTest(external_account_id=external_id):
                report = evaluate_studio_preflight(payload, [{
                    "platform": "facebook",
                    "external_account_id": external_id,
                    "connection_status": "connected",
                    "granted_scopes": ["pages_manage_posts"],
                }])
                self.assertEqual(report.results[0].status.value, "blocked_disconnected")

    def test_facebook_photo_post_requires_image(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["facebook"],
            "variants": {"facebook": {"message": "Photo post", "post_type": "photo"}},
        })
        report = evaluate_studio_preflight(payload, [
            {
                "platform": "facebook",
                "external_account_id": FACEBOOK_PAGE_ID,
                "connection_status": "connected",
                "granted_scopes": ["pages_manage_posts"],
            }
        ])
        self.assertIn("facebook_photo_required", {check.code for check in report.results[0].checks})

    def test_instagram_requires_media_public_url_and_publish_permission(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["instagram"],
            "media": {"media_type": "image", "mime_type": "image/jpeg"},
            "variants": {"instagram": {"caption": "Caption", "post_type": "feed"}},
        })
        report = evaluate_studio_preflight(payload, self.rows)
        result = report.results[0]
        # Missing public media URL is a content-validation blocker; the missing scope is reported separately.
        self.assertEqual(result.status.value, "blocked_validation_error")
        self.assertEqual(result.missing_permissions, ["instagram_content_publish"])
        self.assertIn("instagram_public_media_url_required", {check.code for check in result.checks})

    def test_instagram_caption_and_hashtag_limits_are_enforced(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["instagram"],
            "media": {"media_type": "image", "has_public_url": True},
            "variants": {
                "instagram": {
                    "caption": "C" * 2201,
                    "hashtags": [f"tag{i}" for i in range(31)],
                }
            },
        })
        report = evaluate_studio_preflight(payload, [
            {
                "platform": "instagram",
                "connection_status": "connected",
                "granted_scopes": ["instagram_content_publish"],
            }
        ])
        codes = {check.code for check in report.results[0].checks}
        self.assertIn("instagram_caption_too_long", codes)
        self.assertIn("instagram_hashtags_over_30", codes)
        self.assertEqual(report.results[0].status.value, "blocked_validation_error")

    def test_reauthorization_required_is_reported_as_disconnected(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["facebook"],
            "variants": {"facebook": {"message": "A post"}},
        })
        rows = [{
            "platform": "facebook",
            "external_account_id": FACEBOOK_PAGE_ID,
            "connection_status": "reauthorization_required",
            "granted_scopes": ["pages_read_engagement"],
        }]
        result = evaluate_studio_preflight(payload, rows).results[0]
        self.assertEqual(result.status.value, "blocked_disconnected")
        self.assertEqual(result.connection_status, "reauthorization_required")

    def test_idempotency_key_is_stable_and_changes_with_content(self):
        first = StudioPostPayload.model_validate({
            "target_platforms": ["facebook"],
            "variants": {"facebook": {"message": "First"}},
        })
        same = StudioPostPayload.model_validate({
            "target_platforms": ["facebook"],
            "variants": {"facebook": {"message": "First"}},
        })
        changed = StudioPostPayload.model_validate({
            "target_platforms": ["facebook"],
            "variants": {"facebook": {"message": "Changed"}},
        })
        a = evaluate_studio_preflight(first, self.rows).idempotency_key
        b = evaluate_studio_preflight(same, self.rows).idempotency_key
        c = evaluate_studio_preflight(changed, self.rows).idempotency_key
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_capabilities_show_actual_connections_and_missing_scopes_without_secrets(self):
        capabilities = build_platform_capabilities(self.rows)
        self.assertEqual(capabilities["platforms"]["youtube"]["connection_status"], "connected")
        self.assertEqual(capabilities["platforms"]["youtube"]["missing_permissions"], ["youtube.upload"])
        self.assertFalse(capabilities["platforms"]["youtube"]["can_publish"])
        self.assertEqual(capabilities["persistence_mode"], "browser_local_only")
        self.assertEqual(capabilities["publishing_mode"], "dry_run_only")
        self.assertNotIn("access_token_ciphertext", str(capabilities))
        self.assertNotIn("refresh_token_ciphertext", str(capabilities))

    def test_capabilities_endpoint_is_owner_scoped_and_does_not_expose_tokens_or_scopes(self):
        response = self.client.get("/api/v1/studio/capabilities")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["platforms"]["facebook"]["account_name"], "نشمي أونلاين")
        self.assertEqual(body["platforms"]["facebook"]["missing_permissions"], ["pages_manage_posts"])
        self.assertNotIn("granted_scopes", str(body))
        self.assertNotIn("ciphertext", str(body))
        self.assertIn(("owner_user_id", "owner-1"), self.supabase.query.filters)
        self.assertNotIn("access_token", self.supabase.query.selected_fields)

    def test_preflight_endpoint_returns_owner_scoped_validation_report(self):
        response = self.client.post(
            "/api/v1/studio/preflight",
            json={
                "target_platforms": ["youtube"],
                "media": {"media_type": "video", "mime_type": "video/mp4"},
                "variants": {"youtube": {"title": "A title", "privacy_status": "private"}},
            },
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["overall_status"], "blocked")
        self.assertEqual(body["results"][0]["status"], "blocked_needs_permission")
        self.assertEqual(body["results"][0]["missing_permissions"], ["youtube.upload"])
        self.assertEqual(body["publishing_mode"], "dry_run_only")
        self.assertNotIn("ciphertext", str(body))

    def test_preflight_endpoint_requires_authentication(self):
        app.dependency_overrides.clear()
        response = self.client.get("/api/v1/studio/capabilities")
        self.assertEqual(response.status_code, 401)


    def test_instagram_hashtags_are_combined_deduplicated_and_counted(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["instagram"],
            "media": {"media_type": "image", "has_public_url": True},
            "variants": {"instagram": {
                "caption": "Caption #alpha #Beta #ALPHA",
                "hashtags": ["alpha", "delta"],
            }},
        })
        report = evaluate_studio_preflight(payload, [{
            "platform": "instagram", "connection_status": "connected",
            "granted_scopes": ["instagram_content_publish"],
        }])
        result = report.results[0]
        self.assertEqual(result.normalized_preview["hashtags"], ["alpha", "Beta", "delta"])
        self.assertNotIn("instagram_hashtags_over_30", {c.code for c in result.checks})

    def test_instagram_combined_hashtag_count_over_30_is_blocked(self):
        caption_tags = " ".join(f"#extra{i}" for i in range(2))
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["instagram"],
            "media": {"media_type": "image", "has_public_url": True},
            "variants": {"instagram": {"caption": caption_tags, "hashtags": [f"tag{i}" for i in range(29)]}},
        })
        report = evaluate_studio_preflight(payload, [{
            "platform": "instagram", "connection_status": "connected",
            "granted_scopes": ["instagram_content_publish"],
        }])
        self.assertIn("instagram_hashtags_over_30", {c.code for c in report.results[0].checks})

    def test_instagram_carousel_requires_two_to_ten_declared_items(self):
        connection = [{
            "platform": "instagram", "connection_status": "connected",
            "granted_scopes": ["instagram_content_publish"],
        }]
        for count in (1, 11):
            payload = StudioPostPayload.model_validate({
                "target_platforms": ["instagram"],
                "media": {"media_type": "carousel", "has_public_url": True, "item_count": count},
                "variants": {"instagram": {"caption": "Carousel", "post_type": "carousel"}},
            })
            report = evaluate_studio_preflight(payload, connection)
            self.assertIn("instagram_carousel_item_count_invalid", {c.code for c in report.results[0].checks})
        for count in (2, 10):
            payload = StudioPostPayload.model_validate({
                "target_platforms": ["instagram"],
                "media": {"media_type": "carousel", "has_public_url": True, "item_count": count},
                "variants": {"instagram": {"caption": "Carousel", "post_type": "carousel"}},
            })
            report = evaluate_studio_preflight(payload, connection)
            self.assertNotIn("instagram_carousel_item_count_invalid", {c.code for c in report.results[0].checks})

    def test_instagram_carousel_requires_declared_item_count(self):
        payload = StudioPostPayload.model_validate({
            "target_platforms": ["instagram"],
            "media": {"media_type": "carousel", "has_public_url": True},
            "variants": {"instagram": {"caption": "Carousel", "post_type": "carousel"}},
        })
        report = evaluate_studio_preflight(payload, [{
            "platform": "instagram", "connection_status": "connected",
            "granted_scopes": ["instagram_content_publish"],
        }])
        self.assertIn("instagram_carousel_item_count_required", {c.code for c in report.results[0].checks})

    def test_idempotency_is_canonical_for_platform_order_and_equivalent_timezones(self):
        from datetime import timedelta
        first = StudioPostPayload.model_validate({
            "target_platforms": ["youtube", "facebook"],
            "scheduled_for": datetime(2026, 12, 18, 12, tzinfo=timezone(timedelta(hours=3))),
            "master_text": "Shared text",
            "variants": {"youtube": {"title": "Title"}, "facebook": {"message": "Post"}},
        })
        second = StudioPostPayload.model_validate({
            "target_platforms": ["facebook", "youtube"],
            "scheduled_for": datetime(2026, 12, 18, 9, tzinfo=timezone.utc),
            "master_text": "Shared text",
            "variants": {"facebook": {"message": "Post"}, "youtube": {"title": "Title"}},
        })
        self.assertEqual(
            evaluate_studio_preflight(first, []).idempotency_key,
            evaluate_studio_preflight(second, []).idempotency_key,
        )

    def test_youtube_shorts_duration_limits_are_checked(self):
        connection = [{
            "platform": "youtube", "connection_status": "connected",
            "granted_scopes": ["youtube.upload"],
        }]
        def payload_for(duration):
            return StudioPostPayload.model_validate({
                "target_platforms": ["youtube"],
                "media": {"media_type": "video", "duration_sec": duration, "aspect_ratio": 0.5625},
                "variants": {"youtube": {"title": "Short", "is_short": True}},
            })
        warning = evaluate_studio_preflight(payload_for(90), connection).results[0]
        warning_codes = {c.code for c in warning.checks}
        self.assertIn("youtube_short_duration_over_60s", warning_codes)
        self.assertNotIn("youtube_short_duration_over_180s", warning_codes)
        blocked = evaluate_studio_preflight(payload_for(181), connection).results[0]
        self.assertIn("youtube_short_duration_over_180s", {c.code for c in blocked.checks})

if __name__ == "__main__":
    unittest.main()
