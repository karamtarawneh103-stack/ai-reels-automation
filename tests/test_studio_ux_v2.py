from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NAV_JS = ROOT / "control_api" / "static" / "js" / "studio_nav_v2.js"
PREVIEW_JS = ROOT / "control_api" / "static" / "js" / "studio_preview_modal.js"
UX_CSS = ROOT / "control_api" / "static" / "css" / "studio_ux_v2.css"


class TestStudioUXV2(unittest.TestCase):
    def test_nav_defines_exact_eight_approved_sections(self) -> None:
        source = NAV_JS.read_text(encoding="utf-8")
        ids = re.findall(r'id:\s*"([a-z-]+)"', source)
        self.assertEqual(
            ids,
            [
                "home",
                "live",
                "scheduling",
                "ai-setup",
                "ai-status",
                "library",
                "settings",
                "about",
            ],
        )
        for arabic_label in (
            "الرئيسية",
            "النشر الحي",
            "الجدولة",
            "إعداد برامج النشر التلقائي",
            "حالة برامج النشر التلقائي",
            "مكتبة المحتوى",
            "الحسابات والإعدادات",
            "عن المنصة والتواصل",
        ):
            self.assertIn(arabic_label, source)

    def test_no_threads_or_draft_import_export_added(self) -> None:
        for path in (NAV_JS, PREVIEW_JS, UX_CSS):
            lower = path.read_text(encoding="utf-8").lower()
            self.assertNotIn("threads", lower)
            self.assertNotIn("exportdraft", lower)
            self.assertNotIn("importdraft", lower)

    def test_preview_modal_is_read_only_and_supports_all_platforms(self) -> None:
        source = PREVIEW_JS.read_text(encoding="utf-8")
        for key in ("facebook_feed", "instagram_feed", "instagram_reels", "youtube_video"):
            self.assertIn(key, source)
        # Must never invoke publish endpoints or live publish helpers.
        self.assertNotIn("/api/v1/studio/live-publish", source)
        self.assertNotIn("execute_live_publish_now", source)
        self.assertNotIn("media_publish", source)
        # Accessibility & navigation controls
        self.assertIn('role", "dialog"', source)
        self.assertIn('aria-modal", "true"', source)
        self.assertIn("Escape", source)
        self.assertIn("العودة للتحرير", source)
        self.assertIn("إغلاق", source)
        self.assertIn("phone", source)
        self.assertIn("wide", source)

    def test_css_preserves_rtl_cairo_and_responsive_library_grid(self) -> None:
        css = UX_CSS.read_text(encoding="utf-8")
        self.assertIn("direction: rtl", css)
        self.assertIn('"Cairo"', css)
        self.assertIn('data-cols="4"', css)
        self.assertIn("studio-pv-phone", css)
        self.assertIn("studio-pv-wide", css)
        self.assertIn("studio-topbar-logout", css)

    def test_nav_supports_topbar_logout_and_single_video_playback(self) -> None:
        source = NAV_JS.read_text(encoding="utf-8")
        self.assertIn("mountTopbarLogout", source)
        self.assertIn("ensureSingleVideoPlayback", source)
        self.assertIn("video.pause()", source)


if __name__ == "__main__":
    unittest.main()
