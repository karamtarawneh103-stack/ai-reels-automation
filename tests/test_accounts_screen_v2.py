"""Tests for HT STUDIO Phase 1.5 accounts & settings screen (#accounts) module and styles."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
ACCOUNTS_CSS = STATIC_DIR / "css" / "accounts_screen_v2.css"
ACCOUNTS_JS = STATIC_DIR / "js" / "accounts_screen_v2.js"
TOKENS_CSS = STATIC_DIR / "css" / "tokens.css"


class AccountsScreenV2Test(unittest.TestCase):
    """Verify accounts screen tokens, safety, and JS tabs/badge behavior."""

    def test_accounts_css_uses_defined_tokens_and_mobile_rules(self) -> None:
        css = ACCOUNTS_CSS.read_text(encoding="utf-8")
        tokens = TOKENS_CSS.read_text(encoding="utf-8")
        defined = set(re.findall(r"(--ht-[\w-]+)\s*:", tokens))
        used = set(re.findall(r"var\((--ht-[\w-]+)\)", css))
        self.assertTrue(used)
        self.assertFalse(used - defined, f"Undefined tokens: {used - defined}")
        self.assertIn(".ht-accounts-toolbar", css)
        self.assertIn("@media (max-width: 680px)", css)

    def test_accounts_js_is_safe_and_targets_accounts(self) -> None:
        code = ACCOUNTS_JS.read_text(encoding="utf-8")
        self.assertIn("getElementById('accounts')", code)
        self.assertNotIn("innerHTML", code)
        self.assertNotIn("fetch(", code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)

    @unittest.skipUnless(shutil.which("node"), "node runtime not available")
    def test_accounts_toolbar_behavior_with_node(self) -> None:
        script = f"""
const assert = require('assert');
const accountsMod = require({str(ACCOUNTS_JS)!r});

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

const accounts = makeEl('section');
const yt = makeEl('span');
yt.textContent = 'متصل';
const fb = makeEl('span');
fb.textContent = 'غير متصل';
const ig = makeEl('span');
ig.textContent = 'متصل';

const nodes = {{
  accounts,
  homeYoutubeStatus: yt,
  homeFacebookStatus: fb,
  homeInstagramStatus: ig,
}};
const doc = {{
  getElementById(id) {{ return nodes[id] || null; }},
  createElement(tag) {{ return makeEl(tag); }},
}};

accountsMod.apply(doc);
assert.strictEqual(accounts.getAttribute('data-accounts-tab'), 'connections');

const toolbar = accounts.children[0];
const badge = toolbar.children[1];
assert.strictEqual(badge.textContent, 'الحسابات المتصلة: 2 من 3');
assert.strictEqual(badge.classList.contains('is-warn'), true);

const prefsBtn = toolbar.children[0].children[1];
prefsBtn.click();
assert.strictEqual(accounts.getAttribute('data-accounts-tab'), 'preferences');
assert.strictEqual(prefsBtn.getAttribute('aria-selected'), 'true');

console.log('ACCOUNTS_SCREEN_V2_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("ACCOUNTS_SCREEN_V2_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
