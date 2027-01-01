"""The v3 look is switched on by one attribute and two stylesheets; its typefaces are served from this repository."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "control_api" / "static"
DASHBOARD = (ROOT / "control_api" / "dashboard.html").read_text(encoding="utf-8")
FONTS_CSS = (STATIC / "css" / "fonts.css").read_text(encoding="utf-8")


class ThemeV3WiringTests(unittest.TestCase):
    def test_one_attribute_switches_the_look_on(self) -> None:
        self.assertEqual(DASHBOARD.count('<html lang="ar" dir="rtl" data-ui="v3">'), 1)

    def test_typefaces_load_before_the_theme_and_both_come_last(self) -> None:
        head = DASHBOARD.split("</head>", 1)[0]
        last_screen = head.index("/static/css/accounts_screen_v2.css?v=1")
        fonts = head.index('<link rel="stylesheet" href="/static/css/fonts.css?v=1">')
        theme_tag = '<link rel="stylesheet" href="/static/css/theme_v3.css?v=6">'
        theme = head.index(theme_tag)
        orbital_tag = '<link rel="stylesheet" href="/static/css/auth_orbital.css?v=2">'
        orbital = head.index(orbital_tag)
        self.assertLess(last_screen, fonts)
        self.assertLess(fonts, theme)
        self.assertLess(theme, orbital)
        self.assertNotIn("/static/css/", head[orbital + len(orbital_tag) :])

    def test_every_typeface_file_is_in_the_repository_with_its_licence(self) -> None:
        urls = re.findall(r'url\("(/static/fonts/[^"]+)"\)', FONTS_CSS)
        self.assertEqual(len(urls), 8)
        for url in urls:
            self.assertTrue((ROOT / "control_api" / url.lstrip("/")).is_file(), url)
        self.assertNotIn("http", FONTS_CSS.split("*/", 1)[1])
        for licence in ("IBM-Plex-Sans-Arabic-LICENSE.txt", "Reem-Kufi-LICENSE.txt"):
            self.assertIn("SIL Open Font License", (STATIC / "fonts" / licence).read_text(encoding="utf-8"))

    def test_each_family_covers_arabic_and_latin(self) -> None:
        def covers(block: str, code_point: int) -> bool:
            for token in re.findall(r"U\+([0-9A-Fa-f]+)(?:-([0-9A-Fa-f]+))?", block.split("unicode-range:", 1)[1]):
                low = int(token[0], 16)
                high = int(token[1], 16) if token[1] else low
                if low <= code_point <= high:
                    return True
            return False

        for family in ("IBM Plex Sans Arabic", "Reem Kufi"):
            blocks = [b for b in FONTS_CSS.split("@font-face")[1:] if f'"{family}"' in b]
            self.assertTrue(any(covers(b, 0x0628) for b in blocks), f"{family}: Arabic letter beh")
            self.assertTrue(any(covers(b, 0x0041) for b in blocks), f"{family}: Latin capital A")
            self.assertTrue(all("font-display: swap" in b for b in blocks), family)


    def test_account_lights_in_header_and_updated_in_load_connections(self) -> None:
        header = DASHBOARD.split('<header class="top">', 1)[1].split("</header>", 1)[0]
        self.assertIn('<div id="accountLights" class="account-lights" aria-label="حالة الحسابات المرتبطة">', header)
        for platform, label in (("youtube", "YouTube"), ("facebook", "Facebook"), ("instagram", "Instagram")):
            self.assertIn(
                f'<span class="account-light" data-platform="{platform}" data-state="missing">{label} · غير مرتبط</span>',
                header,
            )
        app_js = (STATIC / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function renderAccountLights(latestByPlatform){", app_js)
        self.assertIn("renderAccountLights(latestByPlatform);", app_js)
        self.assertIn("el.dataset.state=state==='verified'?'connected':state==='stale'?'linked':state==='disconnected'?'missing':'attention';", app_js)
        self.assertIn("accountLightLabels={verified:'متصل'", app_js)

if __name__ == "__main__":
    unittest.main()
