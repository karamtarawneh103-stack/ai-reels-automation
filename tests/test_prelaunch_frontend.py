"""Pre-launch front-end contract: local assets, editor fields, truthful copy."""
from __future__ import annotations

import base64
import hashlib
import re
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from control_api.main import app

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "control_api" / "static" / "vendor"


class PrelaunchFrontendTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.html = self.client.get("/").text

    def test_supabase_library_is_served_by_the_platform_at_a_pinned_version(self):
        scripts = re.findall(r'<script[^>]+src="([^"]+)"', self.html)
        self.assertTrue(scripts)
        for src in scripts:
            self.assertTrue(src.startswith("/static/"), src)
        self.assertNotIn("jsdelivr", self.html)
        self.assertIn('<script src="/static/vendor/supabase-js-2.121.0.umd.js"></script>', self.html)
        response = self.client.get("/static/vendor/supabase-js-2.121.0.umd.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers.get("content-type", ""))
        self.assertEqual(response.headers.get("cache-control"), "public, max-age=31536000, immutable")
        digest = "sha384-" + base64.b64encode(hashlib.sha384(response.content).digest()).decode()
        self.assertIn(digest, (VENDOR / "README.md").read_text(encoding="utf-8"))
        self.assertIn("MIT License", (VENDOR / "supabase-js.LICENSE").read_text(encoding="utf-8"))
        # The library must load before the scripts that create the client.
        self.assertLess(self.html.index("/static/vendor/supabase-js-2.121.0.umd.js"), self.html.index("/static/js/app.js"))

    def test_editor_has_draft_title_and_master_text_before_the_schedule_field(self):
        for element in ("studioDraftTitle", "studioMasterText", "studioMasterCount", "studioMasterLimitNote"):
            self.assertEqual(self.html.count(f'id="{element}"'), 1, element)
        self.assertLess(self.html.index('id="studioDraftTitle"'), self.html.index('id="studioMasterText"'))
        self.assertLess(self.html.index('id="studioMasterText"'), self.html.index('id="studioScheduleFor"'))
        composer = self.client.get("/static/js/studio_composer.js").text
        for marker in ("syncMasterText", "derivedTitle", "htstudio:composer-change", "htstudio:media-library", "failure.errorCode", "snapshot(){"):
            self.assertIn(marker, composer)

    def test_options_the_scheduler_cannot_run_are_labelled(self):
        self.assertIn('<option value="reel">Reel (النشر الفوري فقط)</option>', self.html)
        self.assertIn('<option value="feed">Feed · صورة (النشر الفوري فقط)</option>', self.html)
        self.assertIn('<option value="carousel">Carousel (غير مدعوم حالياً)</option>', self.html)
        self.assertIn('<input id="studioFacebookComment" type="url"', self.html)
        self.assertIn("رابط التعليق الأول HTTPS", self.html)

    def test_page_has_icon_description_and_per_screen_titles(self):
        self.assertIn('<link rel="icon" href="/static/assets/favicon.svg" type="image/svg+xml">', self.html)
        self.assertIn('<meta name="description" content="', self.html)
        js = self.client.get("/static/js/app.js").text
        self.assertIn("document.title=workspaceTitles[target]+' | HT STUDIO'", js)
        for workspace in ("dashboard", "studio", "contentLibrary", "calendar", "queue", "accounts", "platformInfo"):
            self.assertRegex(js, rf"workspaceTitles=\{{[^}}]*\b{workspace}:")

    def test_content_library_is_loaded_on_demand(self):
        js = self.client.get("/static/js/app.js").text
        self.assertIn("target==='contentLibrary'&&contentLoadState==='idle'", js)
        load = js.split("async function loadConnections(token){", 1)[1].split("async function disconnectConnection", 1)[0]
        self.assertIn("libraryOpen&&contentLoadState==='idle'?loadContent(token)", load)
        self.assertNotIn("\n   loadContent(token)\n", load)

    def test_desktop_sidebar_scrolls_on_short_screens(self):
        css = self.client.get("/static/css/studio_ux_v2.css").text
        self.assertIn("@media(min-width:801px){\n .app-sidebar{overflow-y:auto", css)

    def test_publish_card_styles_have_no_dead_toast_rules(self):
        css = self.client.get("/static/css/live_publish.css").text
        self.assertNotIn(".ht-toast", css)
        self.assertNotIn(".ht-spinner", css)

    def test_publish_now_is_a_panel_of_the_editor_without_its_own_fields(self):
        js = self.client.get("/static/js/studio_live_publish.js").text
        css = self.client.get("/static/css/live_publish.css").text
        html = self.client.get("/").text
        self.assertIn("const anchor = $('studioPreflightResult');", js)
        self.assertIn("anchor.insertAdjacentElement('afterend', card);", js)
        for duplicated in ("htLiveCaption", "htLiveTitle", "htLiveMediaId", "htPubYT", "htFbType", "htIgType",
                           "htYtPrivacy", "htLiveConfirm", "htLiveFollowEditor", "<textarea", "<select"):
            self.assertNotIn(duplicated, js)
        for dead in (".ht-timing", ".ht-live-field", ".ht-platform-check", ".ht-live-follow", ".ht-live-confirm"):
            self.assertNotIn(dead, css)
        self.assertIn(".ht-live-summary", css)
        self.assertIn(".ht-live-note.is-blocking", css)
        self.assertIn("studio_live_publish.js?v=6", html)
        self.assertIn("live_publish.css?v=3", html)
        self.assertNotIn("النشر الحي المباشر", html)
        self.assertNotIn("النشر الحي المباشر", self.client.get("/static/js/studio_composer.js").text)

    def test_media_facts_come_from_the_server_and_manual_fields_are_folded(self):
        html = self.client.get("/").text
        js = self.client.get("/static/js/studio_composer.js").text
        css = self.client.get("/static/css/studio_ux_v2.css").text
        self.assertIn('<div id="studioMediaCard" class="studio-media-card" aria-live="polite" hidden></div>', html)
        manual = html.split('<details id="studioMediaManual"', 1)[1].split("</details>", 1)[0]
        for field in ("studioMediaType", "studioMediaUrl", "studioMediaMime", "studioMediaSize",
                      "studioMediaDuration", "studioMediaAspect", "studioMediaItems"):
            self.assertIn(f'id="{field}"', manual)
        self.assertIn("studio_composer.js?v=38", html)
        self.assertIn("studio_ux_v2.css?v=5", html)
        self.assertIn("select.addEventListener('click',()=>useMediaAsset(asset));", js)
        self.assertIn("'/properties',{method:'POST'}", js)
        self.assertIn("if(Number(result.aspect_ratio)>0){applyAssetFacts(", js)
        # The same rule the scheduled worker applies to a Reel.
        self.assertIn("asset.mime_type!=='video/mp4'", js)
        self.assertIn("Math.abs(Number(asset.aspect_ratio)-9/16)>0.01", js)
        self.assertIn("!(d>=3&&d<=90)", js)
        for rule in (".studio-media-card", ".studio-media-badge.is-warn", ".studio-media-manual"):
            self.assertIn(rule, css)

    def test_delete_draft_treats_404_as_already_deleted_on_server(self):
        js = self.client.get("/static/js/studio_composer.js").text
        block = js.split("async function deleteDraftById(id){", 1)[1].split("async function deleteDraft()", 1)[0]
        self.assertIn("error?.status===404", block)
        self.assertIn("else throw error", block)
        self.assertIn("كانت هذه المسودة محذوفة من الخادم؛ أزلناها من القائمة.", block)
        self.assertIn("HTStudioDrafts.remove(id);", block)
        self.assertIn("window.HTStudioWorkflow?.removeDraft(id);", block)
        self.assertIn("window.HTStudioWorkflow?.refresh();", block)


if __name__ == "__main__":
    unittest.main()
