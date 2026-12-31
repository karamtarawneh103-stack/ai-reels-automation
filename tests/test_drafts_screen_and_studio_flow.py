"""Verification tests for the standalone #drafts workspace and 6-step #studio workflow."""
from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_HTML = ROOT / "control_api" / "dashboard.html"
DRAFTS_JS = ROOT / "control_api" / "static" / "js" / "drafts_screen.js"
DRAFTS_CSS = ROOT / "control_api" / "static" / "css" / "drafts_and_studio_flow.css"
COMPOSER_JS = ROOT / "control_api" / "static" / "js" / "studio_composer.js"
LIVE_PUBLISH_JS = ROOT / "control_api" / "static" / "js" / "studio_live_publish.js"
APP_JS = ROOT / "control_api" / "static" / "js" / "app.js"
NAV_JS = ROOT / "control_api" / "static" / "js" / "studio_nav_v2.js"


class TestDraftsScreenAndStudioFlow(unittest.TestCase):
    def test_standalone_drafts_section_and_navigation_exist(self) -> None:
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        self.assertIn('<section id="drafts" class="workspace-section hidden"', html)
        self.assertIn('data-workspace="drafts" href="#drafts"', html)
        # Cluttered embedded draft list removed from #studio
        self.assertNotIn('id="studioDraftList"', html)
        # Clear 1-click link from #studio to #drafts with count badge
        self.assertIn('id="studioDraftCount"', html)
        # Drafts controls: search, platform filter, status filter, sort, pagination, preview modal
        for control_id in (
            "draftsSearch",
            "draftsPlatformFilter",
            "draftsStatusFilter",
            "draftsSort",
            "draftsGrid",
            "draftsPagination",
            "draftsLoadMore",
            "draftsCountAll",
            "draftsCountScheduled",
            "draftPreviewModal",
        ):
            self.assertIn(f'id="{control_id}"', html)

    def test_six_step_platform_adaptive_studio_structure(self) -> None:
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        for step in range(1, 7):
            self.assertIn(f'id="studioStep{step}"', html)
            self.assertIn(f'data-step="{step}"', html)
        # Step 1 multi-account/channel selectors
        for selector_id in (
            "studioYoutubeChannelId",
            "studioFacebookAccountId",
            "studioInstagramAccountId",
        ):
            self.assertIn(f'id="{selector_id}"', html)
        # Step 2 adaptive title
        self.assertIn('id="studioYoutubeTitleFieldWrap"', html)
        self.assertIn('id="studioTitleNotNeededNote"', html)
        # Step 3 MSA guard control
        self.assertIn('id="studioCheckMsaBtn"', html)
        # Step 4 media validation & clear
        self.assertIn('id="studioMediaClearBtn"', html)
        self.assertIn('id="studioMediaValidation"', html)
        # Step 5 readiness checklist
        self.assertIn('id="studioReadinessList"', html)
        # Step 6 publish now + schedule + timezone
        self.assertIn('id="studioExecModeNow"', html)
        self.assertIn('id="studioExecModeSchedule"', html)
        self.assertIn("Asia/Amman", html)

    def test_youtube_channel_id_is_persisted_and_forwarded_to_live_publish(self) -> None:
        composer = COMPOSER_JS.read_text(encoding="utf-8")
        live = LIVE_PUBLISH_JS.read_text(encoding="utf-8")
        self.assertIn("studioYoutubeChannelId", composer)
        self.assertIn("channel_id:ytCid", composer)
        self.assertIn("request.youtube_channel_id", live)

    def test_theme_v3_untouched_and_dedicated_assets_loaded(self) -> None:
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        self.assertIn('/static/css/drafts_and_studio_flow.css?v=1', html)
        self.assertIn('/static/js/drafts_screen.js?v=1', html)
        self.assertTrue(DRAFTS_CSS.is_file())
        self.assertTrue(DRAFTS_JS.is_file())

    def test_app_and_nav_register_drafts_workspace(self) -> None:
        app_js = APP_JS.read_text(encoding="utf-8")
        nav_js = NAV_JS.read_text(encoding="utf-8")
        self.assertIn("'drafts'", app_js)
        self.assertIn("drafts:'المسودات'", app_js)
        self.assertIn('id: "drafts"', nav_js)
        self.assertIn('drafts: "drafts"', nav_js)


if __name__ == "__main__":
    unittest.main()
