"""Tests for HT STUDIO Phase 1.5 analytics screen (#analytics) module and styles."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
ANALYTICS_CSS = STATIC_DIR / "css" / "analytics_screen_v2.css"
ANALYTICS_JS = STATIC_DIR / "js" / "analytics_screen_v2.js"
TOKENS_CSS = STATIC_DIR / "css" / "tokens.css"


class AnalyticsScreenV2Test(unittest.TestCase):
    """Verify analytics screen tokens, safety, and JS range selector behavior."""

    def test_analytics_css_uses_defined_tokens_and_mobile_rules(self) -> None:
        css = ANALYTICS_CSS.read_text(encoding="utf-8")
        tokens = TOKENS_CSS.read_text(encoding="utf-8")
        defined = set(re.findall(r"(--ht-[\w-]+)\s*:", tokens))
        used = set(re.findall(r"var\((--ht-[\w-]+)\)", css))
        self.assertTrue(used)
        self.assertFalse(used - defined, f"Undefined tokens: {used - defined}")
        self.assertIn(".ht-analytics-toolbar", css)
        self.assertIn("@media (max-width: 680px)", css)

    def test_analytics_js_is_safe_and_targets_analytics(self) -> None:
        code = ANALYTICS_JS.read_text(encoding="utf-8")
        self.assertIn("getElementById('analytics')", code)
        self.assertNotIn("innerHTML", code)
        self.assertNotIn("fetch(", code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)

    @unittest.skipUnless(shutil.which("node"), "node runtime not available")
    def test_analytics_toolbar_behavior_with_node(self) -> None:
        script = f"""
const assert = require('assert');
const analyticsMod = require({str(ANALYTICS_JS)!r});

function makeEl(tag) {{
  const attrs = {{}};
  const children = [];
  const listeners = {{}};
  const classes = new Set();
  return {{
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    children,
    classList: {{
      toggle(n, force) {{ if (force) classes.add(n); else classes.delete(n); }},
      contains(n) {{ return classes.has(n); }},
    }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
    appendChild(c) {{ children.push(c); return c; }},
    prepend(c) {{ children.unshift(c); return c; }},
    querySelectorAll(sel) {{
      const m = sel.match(/^\\[([^\\]]+)\\]$/);
      if (!m) return [];
      return children.filter((c) => c.getAttribute(m[1]) !== null);
    }},
    addEventListener(evt, fn) {{ listeners[evt] = fn; }},
    click() {{ if (listeners.click) listeners.click(); }},
  }};
}}

const analytics = makeEl('section');
const doc = {{
  getElementById(id) {{ return id === 'analytics' ? analytics : null; }},
  createElement(tag) {{ return makeEl(tag); }},
}};

analyticsMod.apply(doc);
assert.strictEqual(analytics.getAttribute('data-analytics-range'), '30d');

const toolbar = analytics.children[0];
const summary = toolbar.children[1];
assert.ok(summary.textContent.includes('30'));

const btn90 = toolbar.children[0].children[2];
btn90.click();
assert.strictEqual(analytics.getAttribute('data-analytics-range'), '90d');
assert.strictEqual(btn90.getAttribute('aria-pressed'), 'true');
assert.ok(summary.textContent.includes('90'));

const btn7 = toolbar.children[0].children[0];
btn7.click();
assert.strictEqual(analytics.getAttribute('data-analytics-range'), '7d');
assert.strictEqual(btn7.getAttribute('aria-pressed'), 'true');
assert.strictEqual(btn90.getAttribute('aria-pressed'), 'false');

console.log('ANALYTICS_SCREEN_V2_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("ANALYTICS_SCREEN_V2_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
