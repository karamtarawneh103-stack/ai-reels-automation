"""Tests for HT STUDIO Phase 1.3 design components and showcase page."""

from __future__ import annotations

import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
COMPONENTS_CSS = STATIC_DIR / "css" / "components.css"
SHOWCASE_HTML = STATIC_DIR / "design" / "index.html"


class DesignShowcaseTest(unittest.TestCase):
    """Ensure Phase 1.3 components and /static/design/ showcase are complete."""

    def test_components_css_defines_all_required_primitives(self) -> None:
        css = COMPONENTS_CSS.read_text(encoding="utf-8")
        for selector in (
            ".ht-button",
            ".ht-card",
            ".ht-field",
            ".ht-select",
            ".ht-badge",
            ".ht-table",
            ".ht-tabs",
            ".ht-tab",
            ".ht-dialog",
            ".ht-toast",
            ".ht-skeleton",
            ".ht-empty-state",
            ".ht-error-state",
        ):
            self.assertIn(selector, css)

    def test_showcase_page_is_rtl_and_uses_no_cdn(self) -> None:
        html = SHOWCASE_HTML.read_text(encoding="utf-8")
        self.assertIn('lang="ar"', html)
        self.assertIn('dir="rtl"', html)
        self.assertIn("/static/css/tokens.css", html)
        self.assertIn("/static/css/components.css", html)
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)
        for cls in (
            "ht-select",
            "ht-table",
            "ht-tabs",
            "ht-dialog",
            "ht-toast",
            "ht-skeleton",
            "ht-empty-state",
            "ht-error-state",
        ):
            self.assertIn(cls, html)


if __name__ == "__main__":
    unittest.main()
