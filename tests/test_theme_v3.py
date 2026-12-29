from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
THEME_V3_CSS = ROOT / "control_api" / "static" / "css" / "theme_v3.css"

REQUIRED_TOKENS = (
    "--v3-canvas",
    "--v3-surface",
    "--v3-raised",
    "--v3-line",
    "--v3-text",
    "--v3-muted",
    "--v3-gold",
    "--v3-on-gold",
    "--v3-success",
    "--v3-warning",
    "--v3-danger",
    "--v3-info",
    "--v3-font-ui",
    "--v3-font-display",
    "--v3-space-1",
    "--v3-space-2",
    "--v3-space-3",
    "--v3-space-4",
    "--v3-space-5",
    "--v3-space-6",
    "--v3-space-7",
    "--v3-space-8",
)


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _iter_rule_headers(css_no_comments: str) -> list[str]:
    headers: list[str] = []
    i = 0
    n = len(css_no_comments)
    while i < n:
        brace = css_no_comments.find("{", i)
        if brace == -1:
            break
        header = css_no_comments[i:brace].strip()
        if header.startswith("@media") or header.startswith("@supports"):
            depth = 1
            j = brace + 1
            while j < n and depth > 0:
                if css_no_comments[j] == "{":
                    depth += 1
                elif css_no_comments[j] == "}":
                    depth -= 1
                j += 1
            inner = css_no_comments[brace + 1 : j - 1]
            headers.extend(_iter_rule_headers(inner))
            i = j
        else:
            headers.append(header)
            depth = 1
            j = brace + 1
            while j < n and depth > 0:
                if css_no_comments[j] == "{":
                    depth += 1
                elif css_no_comments[j] == "}":
                    depth -= 1
                j += 1
            i = j
    return headers


class TestThemeV3(unittest.TestCase):
    def test_theme_v3_file_exists(self) -> None:
        self.assertTrue(THEME_V3_CSS.is_file(), "control_api/static/css/theme_v3.css must exist")

    def test_no_important_anywhere(self) -> None:
        css = THEME_V3_CSS.read_text(encoding="utf-8")
        self.assertNotIn("!important", css.lower())

    def test_required_tokens_present(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        for token in REQUIRED_TOKENS:
            self.assertIn(f"{token}:", css, f"Missing required token: {token}")

    def test_hex_colors_only_inside_first_token_block(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8")).lstrip()
        first_block_match = re.match(r'^:root\[data-ui="v3"\]\s*\{([^}]*)\}', css, flags=re.DOTALL)
        self.assertIsNotNone(first_block_match, "First rule must be the :root[data-ui=\"v3\"] token block")
        assert first_block_match is not None
        rest_of_css = css[first_block_match.end() :]
        hex_outside = re.findall(r"#[0-9a-fA-F]{3,8}\b", rest_of_css)
        self.assertEqual(hex_outside, [], f"Hex colors found outside token block: {hex_outside}")

    def test_all_rules_scoped_to_root_data_ui_v3(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        headers = _iter_rule_headers(css)
        self.assertGreater(len(headers), 0, "theme_v3.css must define CSS rules")
        for header in headers:
            if header.startswith("@"):
                self.assertTrue(
                    header.startswith("@media") or header.startswith("@supports"),
                    f"Unexpected at-rule in theme_v3.css: {header}",
                )
                continue
            for selector in header.split(","):
                sel = selector.strip()
                self.assertTrue(
                    sel.startswith(':root[data-ui="v3"]'),
                    f"Selector must start with :root[data-ui=\"v3\"]: {sel!r}",
                )

    def test_focus_visible_and_reduced_motion_present(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        self.assertIn(":focus-visible", css)
        self.assertIn("prefers-reduced-motion", css)


if __name__ == "__main__":
    unittest.main()
