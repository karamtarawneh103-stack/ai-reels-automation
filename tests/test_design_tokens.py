"""Checks for the standalone HT STUDIO design tokens."""
from pathlib import Path
import re
import unittest

CSS = Path(__file__).resolve().parents[1] / "control_api/static/css/tokens.css"


def palette(css, theme):
    if theme == "dark":
        match = re.search(r':root,\s*\[data-theme="dark"\]\s*\{([^}]+)\}', css)
    else:
        match = re.search(r'\[data-theme="light"\]\s*\{([^}]+)\}', css)
    if not match:
        raise AssertionError(f"Missing {theme} palette")
    return dict(re.findall(r"--ht-([\w-]+):\s*(#[0-9a-fA-F]{6});", match.group(1)))


def luminance(color):
    rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    return sum(v * w for v, w in zip(linear, (0.2126, 0.7152, 0.0722)))


def contrast(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


class DesignTokensTest(unittest.TestCase):
    def test_palette_keys_match(self):
        css = CSS.read_text(encoding="utf-8")
        dark, light = (palette(css, theme) for theme in ("dark", "light"))
        self.assertEqual(set(dark), set(light))
        self.assertTrue({"bg", "surface", "text", "text-muted", "accent", "on-accent",
                         "border", "success", "warning", "error", "info"} <= set(dark))

    def test_text_contrast(self):
        css = CSS.read_text(encoding="utf-8")
        for theme in ("dark", "light"):
            colors = palette(css, theme)
            pairs = [(fg, bg) for fg in ("text", "text-muted")
                     for bg in ("bg", "surface", "surface-raised")]
            pairs.append(("on-accent", "accent"))
            for fg, bg in pairs:
                with self.subTest(theme=theme, foreground=fg, background=bg):
                    self.assertGreaterEqual(contrast(colors[fg], colors[bg]), 4.5)

    def test_shared_tokens_and_motion(self):
        css = CSS.read_text(encoding="utf-8")
        for token in ("font", "space-1", "space-4", "radius-md", "shadow",
                      "duration", "layer-modal"):
            self.assertIn(f"--ht-{token}:", css)
        self.assertIn("prefers-reduced-motion: reduce", css)


if __name__ == "__main__":
    unittest.main()
