"""Integration test verifying studio_payload.js mounts all Phase 1.4/1.5 UI assets idempotently."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "control_api" / "static"
PAYLOAD_JS = STATIC_DIR / "js" / "studio_payload.js"


class UiScreensV2IntegrationTest(unittest.TestCase):
    """Verify the dynamic loader injects all screen CSS and JS files once without modifying dashboard.html."""

    def test_all_ui_v2_assets_exist(self) -> None:
        for rel in (
            "css/home_screen_v2.css",
            "css/content_screen_v2.css",
            "css/calendar_screen_v2.css",
            "css/analytics_screen_v2.css",
            "css/accounts_screen_v2.css",
            "js/nav_primary_cta.js",
            "js/home_screen_v2.js",
            "js/content_screen_v2.js",
            "js/calendar_screen_v2.js",
            "js/analytics_screen_v2.js",
            "js/accounts_screen_v2.js",
        ):
            self.assertTrue((STATIC_DIR / rel).is_file(), f"Missing {rel}")

    @unittest.skipUnless(shutil.which("node"), "node runtime not available")
    def test_payload_loader_mounts_assets_once_with_node(self) -> None:
        script = f"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const headChildren = [];
const bodyChildren = [];
const doc = {{
  readyState: 'complete',
  head: {{ appendChild(el) {{ headChildren.push(el); return el; }} }},
  body: {{ appendChild(el) {{ bodyChildren.push(el); return el; }} }},
  createElement(tag) {{ return {{ tagName: tag.toUpperCase(), rel: '', href: '', src: '', defer: false }}; }},
  querySelector(sel) {{
    const linkMatch = sel.match(/^link\\[href="([^"]+)"\\]$/);
    if (linkMatch) return headChildren.find((el) => el.href === linkMatch[1]) || null;
    const scriptMatch = sel.match(/^script\\[src="([^"]+)"\\]$/);
    if (scriptMatch) return bodyChildren.find((el) => el.src === scriptMatch[1]) || null;
    return null;
  }},
}};
const win = {{}};
const code = fs.readFileSync({str(PAYLOAD_JS)!r}, 'utf8');
vm.runInNewContext(code, {{ window: win, document: doc, URL }});

assert.strictEqual(headChildren.length, 5);
assert.strictEqual(bodyChildren.length, 6);
const second = win.HTStudioPayload.mountUiV2Assets(doc);
assert.strictEqual(second.styles, 0);
assert.strictEqual(second.scripts, 0);
assert.strictEqual(typeof win.HTStudioPayload.normalize, 'function');
assert.strictEqual(typeof win.HTStudioPayload.fingerprint, 'function');
console.log('UI_V2_INTEGRATION_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("UI_V2_INTEGRATION_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
