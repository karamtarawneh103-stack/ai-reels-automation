"""Checks for the five primary workspaces and their secondary links."""
from html.parser import HTMLParser
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class NavigationParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.primary = False
        self.primary_links = []
        self.section = None
        self.shortcuts = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "nav" and "primary-nav" in attrs.get("class", "").split():
            self.primary = True
        if tag == "section" and "workspace-section" in attrs.get("class", "").split():
            self.section = attrs.get("id")
        if tag == "a" and "data-workspace-link" in attrs:
            target = attrs.get("data-workspace")
            if self.primary:
                self.primary_links.append(target)
            elif self.section:
                self.shortcuts.setdefault(self.section, []).append(target)

    def handle_endtag(self, tag):
        if tag == "nav" and self.primary:
            self.primary = False


class NavigationTest(unittest.TestCase):
    def test_primary_and_shortcuts(self):
        parser = NavigationParser()
        parser.feed((ROOT / "control_api/dashboard.html").read_text(encoding="utf-8"))
        self.assertEqual(parser.primary_links, ["dashboard", "studio", "drafts", "analytics", "calendar", "queue"])
        self.assertIn("contentLibrary", parser.shortcuts["studio"])
        self.assertIn("drafts", parser.shortcuts["studio"])
        self.assertIn("studio", parser.shortcuts["drafts"])
        self.assertIn("studio", parser.shortcuts["contentLibrary"])
        self.assertIn("accounts", parser.shortcuts["queue"])
        self.assertIn("queue", parser.shortcuts["accounts"])

    def test_group_mapping(self):
        js = (ROOT / "control_api/static/js/studio_nav_v2.js").read_text(encoding="utf-8")
        self.assertIn('contentLibrary: "studio"', js)
        self.assertIn('accounts: "queue"', js)
        self.assertIn('primaryGroup(workspaceId)', js)


if __name__ == "__main__":
    unittest.main()
