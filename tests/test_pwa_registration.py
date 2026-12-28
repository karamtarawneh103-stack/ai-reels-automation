"""Tests for HT STUDIO Phase 1.6 PWA wiring in dashboard.html."""

from __future__ import annotations

import unittest
from pathlib import Path

CONTROL_API = Path(__file__).resolve().parent.parent / "control_api"
DASHBOARD_PATH = CONTROL_API / "dashboard.html"
REGISTER_JS_PATH = CONTROL_API / "static" / "js" / "pwa_register.js"


class PwaRegistrationTest(unittest.TestCase):
    """Verify dashboard links the manifest and registers the worker safely."""

    def test_dashboard_links_manifest_and_registration_script(self) -> None:
        html = DASHBOARD_PATH.read_text(encoding="utf-8")
        self.assertIn(
            '<link rel="manifest" href="/static/manifest.webmanifest">',
            html,
        )
        self.assertIn(
            '<script src="/static/js/pwa_register.js?v=1"></script>',
            html,
        )

    def test_registration_script_uses_static_scope_and_surfaces_errors(self) -> None:
        code = REGISTER_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("'serviceWorker' in navigator", code)
        self.assertIn("'/static/sw.js'", code)
        self.assertIn("{ scope: '/static/' }", code)
        self.assertIn("console.error(", code)
        self.assertIn("window.htNotify(", code)
        self.assertNotIn("innerHTML", code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)


if __name__ == "__main__":
    unittest.main()
