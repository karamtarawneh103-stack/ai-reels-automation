"""Checks for reusable HT STUDIO component styles."""
from pathlib import Path
import re
import unittest

CSS_DIR = Path(__file__).resolve().parents[1] / "control_api/static/css"


class ComponentsTest(unittest.TestCase):
    def test_component_classes(self):
        css = (CSS_DIR / "components.css").read_text(encoding="utf-8")
        for name in ("ht-button", "ht-button--primary", "ht-card", "ht-field",
                     "ht-badge", "ht-badge--success", "ht-badge--warning",
                     "ht-badge--error", "ht-badge--info"):
            with self.subTest(name=name):
                self.assertRegex(css, rf"\.{name}(?![\w-])")

    def test_token_references_exist(self):
        tokens = (CSS_DIR / "tokens.css").read_text(encoding="utf-8")
        css = (CSS_DIR / "components.css").read_text(encoding="utf-8")
        defined = set(re.findall(r"(--ht-[\w-]+)\s*:", tokens))
        used = set(re.findall(r"var\((--ht-[\w-]+)\)", css))
        self.assertTrue(used)
        self.assertFalse(used - defined, f"Undefined tokens: {used - defined}")

    def test_keyboard_focus(self):
        css = (CSS_DIR / "components.css").read_text(encoding="utf-8")
        self.assertIn(".ht-button:focus-visible", css)
        self.assertIn(".ht-field:focus-visible", css)


if __name__ == "__main__":
    unittest.main()
