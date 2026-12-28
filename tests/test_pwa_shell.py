"""Tests for HT STUDIO Phase 1.6 PWA manifest and app-shell service worker."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
MANIFEST_PATH = STATIC_DIR / "manifest.webmanifest"
SW_PATH = STATIC_DIR / "sw.js"


class PwaShellTest(unittest.TestCase):
    """Verify PWA manifest validity and safe app-shell-only service worker."""

    def test_manifest_is_valid_rtl_arabic_and_references_existing_icon(self) -> None:
        raw = MANIFEST_PATH.read_text(encoding="utf-8")
        self.assertNotIn("http://", raw)
        self.assertNotIn("https://", raw)
        data = json.loads(raw)
        self.assertEqual(data["name"], "HT STUDIO")
        self.assertEqual(data["lang"], "ar")
        self.assertEqual(data["dir"], "rtl")
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["background_color"].lower(), "#0b0d10")
        self.assertEqual(data["theme_color"].lower(), "#0b0d10")
        self.assertGreaterEqual(len(data["icons"]), 1)
        icon_src = data["icons"][0]["src"]
        self.assertTrue(icon_src.startswith("/static/"))
        local_icon = STATIC_DIR / icon_src.removeprefix("/static/")
        self.assertTrue(local_icon.is_file(), f"Missing icon asset: {local_icon}")

    def test_service_worker_is_app_shell_only(self) -> None:
        code = SW_PATH.read_text(encoding="utf-8")
        self.assertIn("CACHE_NAME", code)
        self.assertIn('request.method !== "GET"', code)
        self.assertIn('url.pathname.startsWith("/api/")', code)
        self.assertIn('url.pathname.startsWith("/auth/")', code)
        self.assertIn('url.pathname.startsWith("/oauth/")', code)
        self.assertIn('url.pathname.startsWith("/static/")', code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)
        self.assertNotIn("innerHTML", code)


if __name__ == "__main__":
    unittest.main()
