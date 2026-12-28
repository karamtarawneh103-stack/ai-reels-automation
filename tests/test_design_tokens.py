"""Tests for HT STUDIO Phase 1.2 design tokens stylesheet."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

TOKENS_PATH = (
    Path(__file__).resolve().parent.parent
    / "control_api"
    / "static"
    / "css"
    / "tokens.css"
)


def _srgb_to_linear(channel: int) -> float:
    value = channel / 255.0
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def _relative_luminance(hex_color: str) -> float:
    raw = hex_color.lstrip("#")
    r = int(raw[0:2], 16)
    g = int(raw[2:4], 16)
    b = int(raw[4:6], 16)
    return (
        0.2126 * _srgb_to_linear(r)
        + 0.7152 * _srgb_to_linear(g)
        + 0.0722 * _srgb_to_linear(b)
    )


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    lum_a = _relative_luminance(fg_hex)
    lum_b = _relative_luminance(bg_hex)
    lighter = max(lum_a, lum_b)
    darker = min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


def _extract_block_vars(css: str, selector_pattern: str) -> dict[str, str]:
    match = re.search(selector_pattern + r"\s*\{([^}]*)\}", css, re.DOTALL)
    if not match:
        raise AssertionError(f"Block not found for pattern: {selector_pattern}")
    block = match.group(1)
    return dict(re.findall(r"(--ht-[a-z0-9-]+)\s*:\s*([^;]+);", block))


class DesignTokensTest(unittest.TestCase):
    """Verify tokens.css structure, offline compliance, and WCAG contrast."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.css = TOKENS_PATH.read_text(encoding="utf-8")

    def test_tokens_file_exists_and_has_no_cdn_imports(self) -> None:
        self.assertTrue(TOKENS_PATH.is_file())
        self.assertNotIn("http://", self.css)
        self.assertNotIn("https://", self.css)
        self.assertNotIn("@import", self.css)

    def test_dark_and_light_theme_tokens_defined(self) -> None:
        dark = _extract_block_vars(self.css, r':root,\s*\[data-theme="dark"\]')
        light = _extract_block_vars(self.css, r'\[data-theme="light"\]')
        self.assertEqual(dark["--ht-bg-canvas"].lower(), "#0b0d10")
        self.assertEqual(dark["--ht-accent-gold"].lower(), "#d4af37")
        self.assertEqual(light["--ht-accent-gold-fill"].lower(), "#d4af37")
        self.assertEqual(set(dark.keys()), set(light.keys()))

    def test_scale_and_motion_tokens_defined(self) -> None:
        required = (
            "--ht-font-sans:",
            "--ht-text-xs:",
            "--ht-text-base:",
            "--ht-text-3xl:",
            "--ht-space-1:",
            "--ht-space-4:",
            "--ht-space-12:",
            "--ht-radius-sm:",
            "--ht-radius-full:",
            "--ht-duration-fast:",
            "--ht-ease-standard:",
            "prefers-reduced-motion: reduce",
        )
        for token in required:
            self.assertIn(token, self.css)

    def test_wcag_aa_contrast_dark_theme(self) -> None:
        dark = _extract_block_vars(self.css, r':root,\s*\[data-theme="dark"\]')
        surfaces = ("--ht-bg-canvas", "--ht-bg-surface", "--ht-bg-elevated")
        text_tokens = (
            "--ht-text-primary",
            "--ht-text-secondary",
            "--ht-text-muted",
            "--ht-accent-gold",
        )
        for bg_key in surfaces:
            for fg_key in text_tokens:
                ratio = _contrast_ratio(dark[fg_key], dark[bg_key])
                self.assertGreaterEqual(
                    ratio,
                    4.5,
                    f"Dark contrast failed for {fg_key} on {bg_key}: {ratio:.2f}",
                )
        accent_ratio = _contrast_ratio(
            dark["--ht-text-on-accent"], dark["--ht-accent-gold-fill"]
        )
        self.assertGreaterEqual(accent_ratio, 4.5)

    def test_wcag_aa_contrast_light_theme(self) -> None:
        light = _extract_block_vars(self.css, r'\[data-theme="light"\]')
        surfaces = ("--ht-bg-canvas", "--ht-bg-surface", "--ht-bg-elevated")
        text_tokens = (
            "--ht-text-primary",
            "--ht-text-secondary",
            "--ht-text-muted",
            "--ht-accent-gold",
        )
        for bg_key in surfaces:
            for fg_key in text_tokens:
                ratio = _contrast_ratio(light[fg_key], light[bg_key])
                self.assertGreaterEqual(
                    ratio,
                    4.5,
                    f"Light contrast failed for {fg_key} on {bg_key}: {ratio:.2f}",
                )
        accent_ratio = _contrast_ratio(
            light["--ht-text-on-accent"], light["--ht-accent-gold-fill"]
        )
        self.assertGreaterEqual(accent_ratio, 4.5)


if __name__ == "__main__":
    unittest.main()
