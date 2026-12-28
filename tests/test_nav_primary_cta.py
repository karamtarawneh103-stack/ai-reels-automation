"""Tests for HT STUDIO Phase 1.4 primary nav labels and fixed new-post CTA."""

from __future__ import annotations

import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
CTA_JS = STATIC_DIR / "js" / "nav_primary_cta.js"
COMPONENTS_CSS = STATIC_DIR / "css" / "components.css"


class PrimaryNavCtaTest(unittest.TestCase):
    """Ensure Phase 1.4 labels and fixed CTA follow RTL and safety rules."""

    def test_nav_cta_js_defines_five_arabic_labels_and_safe_dom_mount(self) -> None:
        code = CTA_JS.read_text(encoding="utf-8")
        for label in ("الرئيسية", "المحتوى", "التحليلات", "التقويم", "الحسابات والإعدادات", "منشور جديد"):
            self.assertIn(label, code)
        self.assertIn("newPostFab", code)
        self.assertIn("#studio", code)
        self.assertIn(".app-shell", code)
        self.assertNotIn("innerHTML", code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)

    def test_components_css_styles_fixed_fab_with_rtl_logical_properties(self) -> None:
        css = COMPONENTS_CSS.read_text(encoding="utf-8")
        self.assertIn(".ht-fab-new-post", css)
        self.assertIn("position: fixed;", css)
        self.assertIn("inset-inline-end:", css)
        self.assertIn("inset-block-end:", css)
        self.assertIn("84px", css)


if __name__ == "__main__":
    unittest.main()
