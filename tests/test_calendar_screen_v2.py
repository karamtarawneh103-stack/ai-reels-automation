"""Tests for HT STUDIO Phase 1.5 calendar screen (#calendar) module and styles."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
CAL_CSS = STATIC_DIR / "css" / "calendar_screen_v2.css"
CAL_JS = STATIC_DIR / "js" / "calendar_screen_v2.js"
TOKENS_CSS = STATIC_DIR / "css" / "tokens.css"


class CalendarScreenV2Test(unittest.TestCase):
    """Verify calendar screen tokens, RTL safety, and JS toolbar behavior."""

    def test_calendar_css_uses_defined_tokens_and_mobile_rules(self) -> None:
        css = CAL_CSS.read_text(encoding="utf-8")
        tokens = TOKENS_CSS.read_text(encoding="utf-8")
        defined = set(re.findall(r"(--ht-[\w-]+)\s*:", tokens))
        used = set(re.findall(r"var\((--ht-[\w-]+)\)", css))
        self.assertTrue(used)
        self.assertFalse(used - defined, f"Undefined tokens: {used - defined}")
        self.assertIn(".ht-calendar-toolbar", css)
        self.assertIn("@media (max-width: 680px)", css)

    def test_calendar_js_is_safe_and_targets_calendar(self) -> None:
        code = CAL_JS.read_text(encoding="utf-8")
        self.assertIn("getElementById('calendar')", code)
        self.assertNotIn("innerHTML", code)
        self.assertNotIn("fetch(", code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)

    @unittest.skipUnless(shutil.which("node"), "node runtime not available")
    def test_calendar_toolbar_behavior_with_node(self) -> None:
        script = f"""
const assert = require('assert');
const cal = require({str(CAL_JS)!r});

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

const calendar = makeEl('section');
const doc = {{
  getElementById(id) {{ return id === 'calendar' ? calendar : null; }},
  createElement(tag) {{ return makeEl(tag); }},
}};

cal.apply(doc);
assert.strictEqual(calendar.getAttribute('data-calendar-filter'), 'all');
assert.strictEqual(calendar.getAttribute('data-calendar-view'), 'list');

const toolbar = calendar.children[0];
const scheduledBtn = toolbar.children[0].children[1];
scheduledBtn.click();
assert.strictEqual(calendar.getAttribute('data-calendar-filter'), 'scheduled');
assert.strictEqual(scheduledBtn.getAttribute('aria-pressed'), 'true');

const gridBtn = toolbar.children[1].children[1];
gridBtn.click();
assert.strictEqual(calendar.getAttribute('data-calendar-view'), 'grid');
assert.strictEqual(gridBtn.getAttribute('aria-pressed'), 'true');

console.log('CALENDAR_SCREEN_V2_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("CALENDAR_SCREEN_V2_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
