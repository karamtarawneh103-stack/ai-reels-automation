"""Tests for HT STUDIO Phase 1.5 home screen (#dashboard) module and styles."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
HOME_CSS = STATIC_DIR / "css" / "home_screen_v2.css"
HOME_JS = STATIC_DIR / "js" / "home_screen_v2.js"
TOKENS_CSS = STATIC_DIR / "css" / "tokens.css"


class HomeScreenV2Test(unittest.TestCase):
    """Verify home screen CSS tokens, RTL safety, and JS runtime behavior."""

    def test_home_css_uses_defined_tokens_and_mobile_rules(self) -> None:
        css = HOME_CSS.read_text(encoding="utf-8")
        tokens = TOKENS_CSS.read_text(encoding="utf-8")
        defined = set(re.findall(r"(--ht-[\w-]+)\s*:", tokens))
        used = set(re.findall(r"var\((--ht-[\w-]+)\)", css))
        self.assertTrue(used)
        self.assertFalse(used - defined, f"Undefined tokens: {used - defined}")
        self.assertIn("@media (max-width: 680px)", css)
        self.assertIn(".ht-home-quick-actions", css)
        self.assertIn(".ht-home-summary-badge", css)

    def test_home_js_is_safe_and_uses_real_dashboard_ids(self) -> None:
        code = HOME_JS.read_text(encoding="utf-8")
        for dom_id in ("homeYoutubeStatus", "homeFacebookStatus", "homeInstagramStatus", "dashboard"):
            self.assertIn(dom_id, code)
        self.assertNotIn("innerHTML", code)
        self.assertNotIn("fetch(", code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)

    @unittest.skipUnless(shutil.which("node"), "node runtime not available")
    def test_home_screen_behavior_with_node(self) -> None:
        script = f"""
const assert = require('assert');
const home = require({str(HOME_JS)!r});

assert.strictEqual(home.summarizePlatformStates(['loading', 'loading', 'loading']).tone, 'info');
assert.strictEqual(home.summarizePlatformStates(['connected', 'ready', 'connected']).tone, 'success');
assert.strictEqual(home.summarizePlatformStates(['connected', 'disconnected', 'warning']).text, '1 من 3 منصات متصلة');
assert.strictEqual(home.summarizePlatformStates(['error', 'disconnected', 'error']).tone, 'error');

function makeEl(tag) {{
  const attrs = {{}};
  const children = [];
  return {{
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    href: '',
    textContent: '',
    children,
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
    appendChild(child) {{ children.push(child); return child; }},
  }};
}}

const dashboard = makeEl('section');
const heading = makeEl('div');
const states = {{
  homeYoutubeStatus: 'connected',
  homeFacebookStatus: 'ready',
  homeInstagramStatus: 'warning',
}};
const elements = {{ dashboard }};
const doc = {{
  getElementById(id) {{
    if (Object.prototype.hasOwnProperty.call(elements, id)) return elements[id];
    if (Object.prototype.hasOwnProperty.call(states, id)) {{
      return {{ getAttribute: (k) => (k === 'data-state' ? states[id] : null) }};
    }}
    return null;
  }},
  querySelector(sel) {{
    if (sel === '#dashboard .home-accounts-heading') return heading;
    if (sel === '#dashboard .home-focus-card') return null;
    return null;
  }},
  createElement(tag) {{
    const el = makeEl(tag);
    return el;
  }},
}};

home.apply(doc);
const bar = dashboard.children.find((el) => el.id === 'homeQuickActions');
assert.ok(bar);
assert.strictEqual(bar.children.length, 3);
assert.deepStrictEqual(bar.children.map((c) => c.href), ['#studio', '#calendar', '#analytics']);

const badge = heading.children.find((el) => el.id === 'homeConnectionSummaryBadge');
assert.ok(badge);
assert.strictEqual(badge.textContent, '2 من 3 منصات متصلة');
assert.strictEqual(badge.getAttribute('data-tone'), 'warning');

console.log('HOME_SCREEN_V2_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("HOME_SCREEN_V2_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
