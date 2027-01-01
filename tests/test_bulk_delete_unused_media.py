"""Tests for bulk deletion of unused media assets in the media library."""
from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRAFTS_JS = ROOT / "control_api" / "static" / "js" / "studio_drafts.js"
COMPOSER_JS = ROOT / "control_api" / "static" / "js" / "studio_composer.js"


class BulkDeleteUnusedMediaTests(unittest.TestCase):
    def test_delete_all_unused_media_skips_referenced_and_runs_sequentially(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function makeEl(id, tag = 'div') {
  return {
    id, tagName: tag.toUpperCase(), value: '', textContent: '', innerHTML: '',
    hidden: false, disabled: false, checked: false, type: '', className: '',
    dataset: {}, style: {}, children: [], listeners: {}, attributes: {},
    classList: {
      _s: new Set(),
      add(...c) { c.forEach((x) => this._s.add(x)); },
      remove(...c) { c.forEach((x) => this._s.delete(x)); },
      toggle(c, f) { if (f) this._s.add(c); else this._s.delete(c); },
      contains(c) { return this._s.has(c); },
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    appendChild(c) { this.children.push(c); return c; },
    append(...cs) { cs.forEach((c) => this.children.push(c)); },
    replaceChildren(...cs) { this.children = cs.slice(); },
    addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
    dispatch(ev) {
      const fns = this.listeners[ev] || [];
      return Promise.all(fns.map((fn) => fn({ target: this, preventDefault() {} })));
    },
    querySelectorAll() { return []; },
  };
}

function findById(node, targetId) {
  if (!node) return null;
  if (node.id === targetId) return node;
  for (const ch of node.children || []) {
    const hit = findById(ch, targetId);
    if (hit) return hit;
  }
  return null;
}

const ids = [
  'studioMediaLibrary', 'studioMediaCard', 'studioMediaPreview', 'studioMediaFile',
  'studioMediaUpload', 'studioMediaState', 'studioMediaType', 'studioMediaUrl',
  'studioMediaMime', 'studioMediaSize', 'studioMediaDuration', 'studioMediaAspect',
  'studioMediaItems', 'studioDraftTitle', 'studioMasterText', 'studioScheduleFor',
  'studioDeleteDraft', 'studioPreflight', 'studioSaveState', 'studioPreflightResult',
  'studioPreview', 'studioCapabilities', 'studioYoutubeChannel', 'studioYoutubeTitle',
  'studioYoutubeDescription', 'studioYoutubeTags', 'studioYoutubePrivacy',
  'studioYoutubeShort', 'studioFacebookMessage', 'studioFacebookType',
  'studioFacebookLink', 'studioFacebookComment', 'studioInstagramCaption',
  'studioInstagramType', 'studioInstagramTags', 'studioInstagramCover',
  'studioMasterCount', 'studioMasterLimitNote',
];
const elements = {};
ids.forEach((id) => { elements[id] = makeEl(id); });

const store = {};
const confirmCalls = [];
const notifyCalls = [];
const deleteCalls = [];
let inFlight = 0;
let maxConcurrent = 0;
let serverMedia = [
  { id: '11111111-1111-4111-8111-111111111111', original_filename: 'used.mp4', media_type: 'video', mime_type: 'video/mp4', size_bytes: 2000000 },
  { id: '22222222-2222-4222-8222-222222222222', original_filename: 'free1.jpg', media_type: 'image', mime_type: 'image/jpeg', size_bytes: 500000 },
  { id: '33333333-3333-4333-8333-333333333333', original_filename: 'free2.png', media_type: 'image', mime_type: 'image/png', size_bytes: 500000 },
];

const doc = {
  readyState: 'complete',
  getElementById: (id) => elements[id] || findById(elements.studioMediaLibrary, id),
  createElement: (tag) => makeEl('', tag),
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: () => {},
  dispatchEvent: () => {},
};

const sandbox = {
  window: null,
  document: doc,
  CustomEvent: function CustomEvent(t, o) { this.type = t; this.detail = o && o.detail; },
  localStorage: {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  },
  HTStudioPreviews: { render() {} },
  HTStudioPayload: { build() { return {}; } },
  HTStudioWorkflow: { removeDraft() {}, refresh() {} },
  htConfirm: async (msg, opts) => {
    confirmCalls.push({ msg, opts });
    return true;
  },
  htNotify: (msg, opts) => {
    notifyCalls.push({ msg, opts });
  },
  fetch: async (url, opts = {}) => {
    if (url === '/api/v1/studio/media' && (!opts.method || opts.method === 'GET')) {
      return { ok: true, status: 200, json: async () => ({ items: serverMedia }) };
    }
    if (opts.method === 'DELETE' && url.startsWith('/api/v1/studio/media/')) {
      inFlight += 1;
      maxConcurrent = Math.max(maxConcurrent, inFlight);
      deleteCalls.push(url);
      await new Promise((r) => setTimeout(r, 5));
      inFlight -= 1;
      if (url.endsWith('/22222222-2222-4222-8222-222222222222')) {
        serverMedia = serverMedia.filter((m) => m.id !== '22222222-2222-4222-8222-222222222222');
        return { ok: true, status: 200, json: async () => ({ deleted: true }) };
      }
      return { ok: false, status: 503, json: async () => ({ detail: 'storage error' }) };
    }
    if (url === '/api/v1/studio/drafts') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          items: [
            {
              id: 'draft-1',
              title: 'مسودة بوسيط',
              updated_at: '2027-01-01T01:00:00Z',
              payload: {
                target_platforms: ['facebook'],
                master_text: 'hello',
                media: { media_type: 'video', asset_id: '11111111-1111-4111-8111-111111111111', has_public_url: false },
              },
            },
          ],
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ platforms: {} }) };
  },
  console,
  setTimeout,
  clearTimeout,
  URL,
  encodeURIComponent,
};
sandbox.window = sandbox;

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox); // studio_drafts
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox); // studio_composer

(async () => {
  sandbox.HTStudioComposer.setUser('owner-1', 'tok-1', async () => ({ access_token: 'tok-1' }));
  await new Promise((r) => setTimeout(r, 40));

  const btn = findById(elements.studioMediaLibrary, 'studioDeleteUnusedMedia');
  assert.ok(btn, 'Delete all unused media button must render');
  assert.strictEqual(btn.textContent, 'حذف كل الوسائط غير المستخدمة');
  assert.strictEqual(btn.disabled, false);

  await btn.dispatch('click');
  await new Promise((r) => setTimeout(r, 80));

  // Single confirmation stating deletion is permanent and mentioning count 2.
  assert.strictEqual(confirmCalls.length, 1);
  assert.ok(confirmCalls[0].msg.includes('2'), confirmCalls[0].msg);
  assert.ok(confirmCalls[0].msg.includes('نهائياً'), confirmCalls[0].msg);

  // Sequential deletes ONLY for the 2 unused assets, never 11111111-1111-4111-8111-111111111111.
  assert.strictEqual(maxConcurrent, 1);
  assert.strictEqual(deleteCalls.length, 2);
  assert.ok(!deleteCalls.some((u) => u.includes('11111111-1111-4111-8111-111111111111')));

  // Single summary notification with 1 deleted and 1 failed.
  assert.strictEqual(notifyCalls.length, 1);
  assert.ok(notifyCalls[0].msg.includes('1') && notifyCalls[0].msg.includes('تعذر حذف 1'), notifyCalls[0].msg);

  console.log(JSON.stringify({ ok: true, deleteCalls, notify: notifyCalls[0].msg }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", script, str(DRAFTS_JS), str(COMPOSER_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
