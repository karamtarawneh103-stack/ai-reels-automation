from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DASHBOARD_HTML = ROOT / "control_api" / "dashboard.html"
PAYLOAD_JS = ROOT / "control_api" / "static" / "js" / "studio_payload.js"
CSS_DIR = ROOT / "control_api" / "static" / "css"
JS_DIR = ROOT / "control_api" / "static" / "js"

UI_V2_CSS = (
    "home_screen_v2.css",
    "content_screen_v2.css",
    "accounts_screen_v2.css",
)

UI_V2_JS = (
    "nav_primary_cta.js",
    "home_screen_v2.js",
    "content_screen_v2.js",
    "accounts_screen_v2.js",
)


class TestUiScreensV2Integration(unittest.TestCase):
    def test_all_ui_v2_assets_exist(self) -> None:
        for name in UI_V2_CSS:
            self.assertTrue((CSS_DIR / name).is_file(), f"Missing CSS asset: {name}")
        for name in UI_V2_JS:
            self.assertTrue((JS_DIR / name).is_file(), f"Missing JS asset: {name}")

    def test_studio_payload_has_no_dom_injection(self) -> None:
        source = PAYLOAD_JS.read_text(encoding="utf-8")
        self.assertNotIn("createElement", source)
        self.assertIn("function normalize(", source)
        self.assertIn("function fingerprint(", source)
        self.assertIn("window.HTStudioPayload={normalize,fingerprint};", source)

    def test_dashboard_stylesheet_order_and_static_ui_v2_css_tags(self) -> None:
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        head_html = html.split("</head>", 1)[0]

        tokens_pos = head_html.index('/static/css/tokens.css?v=1')
        app_pos = head_html.index('/static/css/app.css?v=46')
        analytics_pos = head_html.index('/static/css/analytics.css?v=1')
        components_pos = head_html.index('/static/css/components.css?v=2')

        self.assertLess(tokens_pos, app_pos)
        self.assertLess(analytics_pos, components_pos)

        prev_pos = components_pos
        for name in UI_V2_CSS:
            tag = f'<link rel="stylesheet" href="/static/css/{name}?v=1">'
            pos = head_html.index(tag)
            self.assertGreater(pos, prev_pos, f"{name} must appear after previous stylesheet tag in <head>")
            prev_pos = pos

    def test_dashboard_static_ui_v2_script_tags_and_order(self) -> None:
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        prev_pos = html.index('/static/js/studio_analytics.js?v=4')

        js_versions = {
            "nav_primary_cta.js": 1,
            "home_screen_v2.js": 2,
            "content_screen_v2.js": 1,
            "accounts_screen_v2.js": 2,
        }
        for name in UI_V2_JS:
            tag = f'<script src="/static/js/{name}?v={js_versions[name]}"></script>'
            pos = html.index(tag)
            self.assertGreater(pos, prev_pos, f"{name} must appear in required order after existing app scripts")
            prev_pos = pos


if __name__ == "__main__":
    unittest.main()
