"""Tests for HT STUDIO Phase 1.4 primary nav labels, routing, and fixed new-post CTA."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
CTA_JS = STATIC_DIR / "js" / "nav_primary_cta.js"
COMPONENTS_CSS = STATIC_DIR / "css" / "components.css"


class PrimaryNavCtaTest(unittest.TestCase):
    """Ensure Phase 1.4 labels, routing, and fixed CTA follow RTL and safety rules."""

    def test_nav_cta_js_defines_five_arabic_labels_and_safe_dom_mount(self) -> None:
        code = CTA_JS.read_text(encoding="utf-8")
        for label in ("الرئيسية", "المحتوى", "التحليلات", "التقويم", "الحسابات والإعدادات", "منشور جديد"):
            self.assertIn(label, code)
        self.assertIn("target: 'accounts'", code)
        self.assertIn("newPostFab", code)
        self.assertIn("#studio", code)
        self.assertIn(".app-shell", code)
        self.assertNotIn("innerHTML", code)
        self.assertNotIn("http://", code)
        self.assertNotIn("https://", code)

    def test_components_css_styles_fixed_fab_with_rtl_logical_properties(self) -> None:
        css = COMPONENTS_CSS.read_text(encoding="utf-8")
        self.assertIn(".ht-fab-new-post", css)
        self.assertIn("position: fixed;", css)
        self.assertIn("inset-inline-end:", css)
        self.assertIn("inset-block-end:", css)
        self.assertIn("84px", css)

    @unittest.skipUnless(shutil.which("node"), "node runtime not available")
    def test_nav_routing_and_new_post_cta_behavior_with_node(self) -> None:
        script = f"""
const assert = require('assert');
const cta = require({str(CTA_JS)!r});

function makeEl(tag, initialAttrs) {{
  const attrs = {{ ...(initialAttrs || {{}}) }};
  const listeners = {{}};
  const children = [];
  const classes = new Set();
  let text = '';
  return {{
    tagName: tag.toUpperCase(),
    get textContent() {{ return text; }},
    set textContent(val) {{
      text = String(val);
      if (text === '') children.length = 0;
    }},
    children,
    classList: {{
      toggle(name, force) {{
        if (force) classes.add(name);
        else classes.delete(name);
      }},
      contains(name) {{
        return classes.has(name);
      }},
    }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
    appendChild(child) {{ children.push(child); return child; }},
    querySelector(sel) {{
      if (sel === 'span') return children.find((c) => c.tagName === 'SPAN') || null;
      return null;
    }},
    addEventListener(evt, fn) {{ listeners[evt] = fn; }},
    trigger(evt) {{ if (listeners[evt]) listeners[evt](); }},
    set href(val) {{ attrs.href = val; }},
    get href() {{ return attrs.href; }},
  }};
}}

const navLinks = {{
  dashboard: makeEl('a', {{ 'data-workspace': 'dashboard', href: '#dashboard' }}),
  studio: makeEl('a', {{ 'data-workspace': 'studio', href: '#studio' }}),
  analytics: makeEl('a', {{ 'data-workspace': 'analytics', href: '#analytics' }}),
  calendar: makeEl('a', {{ 'data-workspace': 'calendar', href: '#calendar' }}),
  queue: makeEl('a', {{ 'data-workspace': 'queue', href: '#queue' }}),
}};
Object.values(navLinks).forEach((el) => {{
  const icon = makeEl('span');
  icon.textContent = '*';
  el.appendChild(icon);
}});

const shell = makeEl('div');
let focused = false;
const editor = {{ focus() {{ focused = true; }} }};
const loc = {{ hash: '#dashboard' }};
let fabRef = null;
const doc = {{
  querySelector(sel) {{
    if (sel === '.app-shell') return shell;
    const match = sel.match(/\\.primary-nav \\[data-workspace="([^"]+)"\\]/);
    if (!match) return null;
    const key = match[1];
    return Object.values(navLinks).find((el) => el.getAttribute('data-workspace') === key) || null;
  }},
  getElementById(id) {{
    if (id === 'newPostFab') return fabRef;
    if (id === 'studioMasterText') return editor;
    return null;
  }},
  createElement(tag) {{ return makeEl(tag); }},
  createTextNode(text) {{ return {{ tagName: '#TEXT', textContent: text }}; }},
}};

const win = {{
  location: loc,
  addEventListener() {{}},
}};

cta.apply(doc, win);
fabRef = shell.children.find((el) => el.id === 'newPostFab');

// 5th link ("الحسابات والإعدادات") must route to #accounts, not #queue.
assert.strictEqual(navLinks.queue.getAttribute('data-workspace'), 'accounts');
assert.strictEqual(navLinks.queue.getAttribute('href'), '#accounts');
assert.strictEqual(navLinks.queue.children[1].textContent, 'الحسابات والإعدادات');

// 2nd link ("المحتوى") must route to #studio.
assert.strictEqual(navLinks.studio.getAttribute('data-workspace'), 'studio');
assert.strictEqual(navLinks.studio.getAttribute('href'), '#studio');
assert.strictEqual(navLinks.studio.children[1].textContent, 'المحتوى');

// Active group highlight works for #accounts, #settings, and #queue.
loc.hash = '#accounts';
cta.syncActiveNavGroup(doc, loc);
assert.strictEqual(navLinks.queue.classList.contains('is-current-group'), true);
loc.hash = '#settings';
cta.syncActiveNavGroup(doc, loc);
assert.strictEqual(navLinks.queue.classList.contains('is-current-group'), true);
loc.hash = '#queue';
cta.syncActiveNavGroup(doc, loc);
assert.strictEqual(navLinks.queue.classList.contains('is-current-group'), true);
loc.hash = '#analytics';
cta.syncActiveNavGroup(doc, loc);
assert.strictEqual(navLinks.queue.classList.contains('is-current-group'), false);

// Fixed "منشور جديد" CTA navigates to #studio and focuses the editor.
assert.ok(fabRef);
assert.strictEqual(fabRef.href, '#studio');
assert.strictEqual(fabRef.getAttribute('aria-label'), 'منشور جديد');
fabRef.trigger('click');
assert.strictEqual(loc.hash, '#studio');
assert.strictEqual(focused, true);

console.log('NAV_1_4_BEHAVIOR_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("NAV_1_4_BEHAVIOR_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
