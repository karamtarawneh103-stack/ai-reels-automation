"""Tests for HT STUDIO Phase 1.5 content/studio screen module and styles."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
CONTENT_CSS = STATIC_DIR / "css" / "content_screen_v2.css"
CONTENT_JS = STATIC_DIR / "js" / "content_screen_v2.js"
TOKENS_CSS = STATIC_DIR / "css" / "tokens.css"


class ContentScreenV2Test(unittest.TestCase):
    """Verify content screen tokens, RTL safety, and JS runtime behavior."""

    def test_content_css_uses_defined_tokens_and_mobile_rules(self) -> None:
        css = CONTENT_CSS.read_text(encoding="utf-8")
        tokens = TOKENS_CSS.read_text(encoding="utf-8")
        defined = set(re.findall(r"(--ht-[\w-]+)\s*:", tokens))
        used = set(re.findall(r"var\((--ht-[\w-]+)\)", css))
        self.assertTrue(used)
        self.assertFalse(used - defined, f"Undefined tokens: {used - defined}")
        self.assertIn(".ht-content-tabs", css)
        self.assertIn(".ht-char-meter", css)
        self.assertIn("@media (max-width: 680px)", css)

    def test_content_js_is_safe_and_uses_real_ids(self) -> None:
        code = CONTENT_JS.read_text(encoding="utf-8")
        for dom_id in ("studio", "contentLibrary", "studioInstagramCaption", "studioYoutubeTitle"):
            self.assertIn(dom_id, code)
        self.assertNotIn("innerHTML", code)
        self.assertNotIn("fetch(", code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)

    @unittest.skipUnless(shutil.which("node"), "node runtime not available")
    def test_content_screen_behavior_with_node(self) -> None:
        script = f"""
const assert = require('assert');
const content = require({str(CONTENT_JS)!r});

assert.strictEqual(content.computeCharBudget('hello', 100, 0.9).tone, 'info');
assert.strictEqual(content.computeCharBudget('a'.repeat(92), 100, 0.9).tone, 'warning');
assert.strictEqual(content.computeCharBudget('a'.repeat(105), 100, 0.9).tone, 'error');
assert.strictEqual(content.computeCharBudget('abc', 100, 0.9).text, '3 / 100 حرف');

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
    prepend(child) {{ children.unshift(child); return child; }},
  }};
}}

const studio = makeEl('section');
const contentLibrary = makeEl('section');
const igParent = makeEl('label');
const igField = {{
  value: 'مرحباً',
  parentNode: igParent,
  listeners: {{}},
  addEventListener(evt, fn) {{ this.listeners[evt] = fn; }},
}};
const map = {{ studio, contentLibrary, studioInstagramCaption: igField }};
const doc = {{
  getElementById(id) {{ return Object.prototype.hasOwnProperty.call(map, id) ? map[id] : null; }},
  createElement(tag) {{ return makeEl(tag); }},
}};

content.apply(doc);
assert.strictEqual(studio.children[0].id, 'contentTabs_studio');
assert.strictEqual(contentLibrary.children[0].id, 'contentTabs_contentLibrary');
assert.strictEqual(studio.children[0].children[0].getAttribute('aria-current'), 'page');
assert.strictEqual(contentLibrary.children[0].children[1].getAttribute('aria-current'), 'page');
assert.strictEqual(igParent.children[0].textContent, '6 / 2200 حرف');

console.log('CONTENT_SCREEN_V2_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("CONTENT_SCREEN_V2_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
