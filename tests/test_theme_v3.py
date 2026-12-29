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

SIDEBAR_LAYOUT_SELECTORS = (
    re.compile(r"(?:^|\s)aside\.app-sidebar(?::[a-z-]+)?$"),
    re.compile(r"(?:^|\s)(?:nav)?\.sidebar-nav(?:\.[a-z0-9_-]+)*(?::[a-z-]+)?$"),
    re.compile(r"(?:^|\s)(?:nav)?\.sidebar-nav(?:\.[a-z0-9_-]+)*\s+a(?:\.[a-z0-9_-]+|\[[^\]]+\]|:[a-z-]+)*$"),
    re.compile(r"(?:^|\s)a\.sidebar-brand(?::[a-z-]+)?$"),
    re.compile(r"(?:^|\s)(?:div)?\.sidebar-label(?::[a-z-]+)?$"),
    re.compile(r"(?:^|\s)(?:div)?\.sidebar-owner-menu(?::[a-z-]+)?$"),
    re.compile(r"(?:^|\s)(?:div)?\.sidebar-foot(?::[a-z-]+)?$"),
    re.compile(r"(?:^|\s)(?:button)?\.mobile-more-toggle(?::[a-z-]+)?$"),
    re.compile(r"(?:^|\s)(?:div)?\.mobile-more-menu(?::[a-z-]+)?$"),
)

LAYOUT_PROPERTY_PREFIXES = (
    "display",
    "position",
    "flex",
    "grid",
    "width",
    "min-width",
    "max-width",
    "height",
    "min-height",
    "max-height",
    "inset",
    "top",
    "right",
    "bottom",
    "left",
    "padding",
    "margin",
    "gap",
    "row-gap",
    "column-gap",
)


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _iter_rules(css_no_comments: str, media_stack: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], str, str]]:
    rules: list[tuple[tuple[str, ...], str, str]] = []
    i = 0
    n = len(css_no_comments)
    while i < n:
        brace = css_no_comments.find("{", i)
        if brace == -1:
            break
        header = css_no_comments[i:brace].strip()
        depth = 1
        j = brace + 1
        while j < n and depth > 0:
            if css_no_comments[j] == "{":
                depth += 1
            elif css_no_comments[j] == "}":
                depth -= 1
            j += 1
        body = css_no_comments[brace + 1 : j - 1]
        if header.startswith("@media") or header.startswith("@supports"):
            rules.extend(_iter_rules(body, media_stack + (header,)))
        else:
            rules.append((media_stack, header, body))
        i = j
    return rules


def _parse_property_names(body: str) -> list[str]:
    names: list[str] = []
    for declaration in body.split(";"):
        part = declaration.strip()
        if not part or ":" not in part:
            continue
        prop = part.split(":", 1)[0].strip().lower()
        if prop:
            names.append(prop)
    return names


def _is_layout_property(prop: str) -> bool:
    for prefix in LAYOUT_PROPERTY_PREFIXES:
        if prop == prefix or prop.startswith(f"{prefix}-"):
            return True
    return False


def _is_sidebar_layout_target(selector: str) -> bool:
    cleaned = re.sub(r"\s+", " ", selector.strip())
    return any(pattern.search(cleaned) for pattern in SIDEBAR_LAYOUT_SELECTORS)


def _in_desktop_min_width_681(media_stack: tuple[str, ...]) -> bool:
    return any(re.search(r"min-width\s*:\s*681px", media) for media in media_stack)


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
        self.assertIsNotNone(first_block_match, 'First rule must be the :root[data-ui="v3"] token block')
        assert first_block_match is not None
        rest_of_css = css[first_block_match.end() :]
        hex_outside = re.findall(r"#[0-9a-fA-F]{3,8}\b", rest_of_css)
        self.assertEqual(hex_outside, [], f"Hex colors found outside token block: {hex_outside}")

    def test_all_rules_scoped_to_root_data_ui_v3(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        rules = _iter_rules(css)
        self.assertGreater(len(rules), 0, "theme_v3.css must define CSS rules")
        for _, header, _ in rules:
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
                    f'Selector must start with :root[data-ui="v3"]: {sel!r}',
                )

    def test_focus_visible_and_reduced_motion_present(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        self.assertIn(":focus-visible", css)
        self.assertIn("prefers-reduced-motion", css)

    def test_sidebar_layout_rules_only_inside_desktop_media_query(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        self.assertIn("min-width: 681px", css)
        self.assertNotIn("719px", css)
        violations: list[str] = []
        for media_stack, header, body in _iter_rules(css):
            if _in_desktop_min_width_681(media_stack):
                continue
            props = [prop for prop in _parse_property_names(body) if _is_layout_property(prop)]
            if not props:
                continue
            for selector in header.split(","):
                sel = selector.strip()
                if _is_sidebar_layout_target(sel):
                    violations.append(f"{sel} -> {props}")
        self.assertEqual(
            violations,
            [],
            f"Sidebar layout properties must be inside @media (min-width: 681px) only: {violations}",
        )

    def test_no_bare_button_selector_after_root(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        bare_button_re = re.compile(r'^:root\[data-ui="v3"\]\s+button(?::[a-z-]+)?$')
        violations: list[str] = []
        for _, header, _ in _iter_rules(css):
            for selector in header.split(","):
                sel = re.sub(r"\s+", " ", selector.strip())
                if bare_button_re.match(sel):
                    violations.append(sel)
        self.assertEqual(
            violations,
            [],
            f'No rule may use a bare button selector after :root[data-ui="v3"]: {violations}',
        )

    def test_scoped_general_button_rules_have_no_display_or_width(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        scoped_button_re = re.compile(
            r'^:root\[data-ui="v3"\]\s+(?:\.workspace-section|aside\.app-sidebar)\s+button(?::[a-z-]+)?$'
        )
        violations: list[str] = []
        for _, header, body in _iter_rules(css):
            props = _parse_property_names(body)
            forbidden = [prop for prop in props if prop in {"display", "width"}]
            if not forbidden:
                continue
            for selector in header.split(","):
                sel = re.sub(r"\s+", " ", selector.strip())
                if scoped_button_re.match(sel):
                    violations.append(f"{sel} -> {forbidden}")
        self.assertEqual(
            violations,
            [],
            f"Scoped general button rules must not set display or width: {violations}",
        )

    def test_login_button_rule_present(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        has_login_rule = any("#loginBtn" in header for _, header, _ in _iter_rules(css))
        self.assertTrue(has_login_rule, "theme_v3.css must define a rule for #loginBtn")

    def test_legacy_local_draft_controls_hidden_rules_present(self) -> None:
        css = _strip_comments(THEME_V3_CSS.read_text(encoding="utf-8"))
        required_selectors = (
            ':root[data-ui="v3"] .sidebar-owner-menu .owner-menu-actions > :not(#logoutSidebarBtn)',
            ':root[data-ui="v3"] .mobile-owner-actions > :not(button.secondary)',
            ':root[data-ui="v3"] .owner-menu-title',
        )
        rules = _iter_rules(css)
        for target in required_selectors:
            matched = False
            for _, header, body in rules:
                selectors = [re.sub(r"\s+", " ", s.strip()) for s in header.split(",")]
                if target in selectors and re.search(r"display\s*:\s*none\b", body):
                    matched = True
                    break
            self.assertTrue(matched, f"Missing display: none rule for {target}")


if __name__ == "__main__":
    unittest.main()
