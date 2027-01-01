"""Tests for LTR/bidi isolation of media filenames in Arabic RTL UI."""
from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRAFTS_JS = ROOT / "control_api" / "static" / "js" / "studio_drafts.js"
COMPOSER_JS = ROOT / "control_api" / "static" / "js" / "studio_composer.js"


class MediaFilenameBidiTests(unittest.TestCase):
    def test_filename_is_isolated_in_library_card_and_delete_confirm(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function makeEl(id, tag = 'div') {
  return {
    id, tagName: tag.toUpperCase(), value: '', textContent: '', innerHTML: '',
    hidden: false, disabled: false, checked: false, dir: '', type: '', className: '',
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

function findAll(node, pred, out = []) {
  if (!node) return out;
  if (pred(node)) out.push(node);
  for (const ch of node.children || []) findAll(ch, pred, out);
  return out;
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
const confirmMessages = [];
const asset = {
  id: '44444444-4444-4444-8444-444444444444',
  original_filename: '1000508036.jpg',
  media_type: 'image',
  mime_type: 'image/jpeg',
  size_bytes: 400000,
  width: 1080,
  height: 1920,
  aspect_ratio: 0.5625,
};

const doc = {
  readyState: 'complete',
  getElementById: (id) => elements[id] || null,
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
  htConfirm: async (msg) => {
    confirmMessages.push(msg);
    return false;
  },
  htNotify: () => {},
  fetch: async (url) => {
    if (url === '/api/v1/studio/media') {
      return { ok: true, status: 200, json: async () => ({ items: [asset] }) };
    }
    if (url.endsWith('/download-url')) {
      return { ok: true, status: 200, json: async () => ({ download_url: 'https://example.invalid/a.jpg', media_type: 'image', size_bytes: 400000 }) };
    }
    return { ok: true, status: 200, json: async () => ({ items: [], platforms: {} }) };
  },
  console,
  setTimeout,
  clearTimeout,
  URL,
  encodeURIComponent,
};
sandbox.window = sandbox;

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);

(async () => {
  sandbox.HTStudioComposer.setUser('owner-1', 'tok-1', async () => ({ access_token: 'tok-1' }));
  await new Promise((r) => setTimeout(r, 40));

  // 1. Media library item uses <bdi dir="ltr"> for filename
  const libBdis = findAll(elements.studioMediaLibrary, (n) => n.tagName === 'BDI');
  assert.strictEqual(libBdis.length, 1);
  assert.strictEqual(libBdis[0].dir, 'ltr');
  assert.strictEqual(libBdis[0].textContent, '1000508036.jpg');

  // 2. Selecting asset renders media card with <bdi dir="ltr"> for filename
  const useBtn = findAll(elements.studioMediaLibrary, (n) => n.tagName === 'BUTTON' && n.textContent === 'استخدام')[0];
  assert.ok(useBtn);
  await useBtn.dispatch('click');
  await new Promise((r) => setTimeout(r, 20));
  const cardBdis = findAll(elements.studioMediaCard, (n) => n.tagName === 'BDI');
  assert.strictEqual(cardBdis.length, 1);
  assert.strictEqual(cardBdis[0].dir, 'ltr');
  assert.strictEqual(cardBdis[0].textContent, '1000508036.jpg');

  // 3. Delete confirmation wraps filename with U+2066 and U+2069
  const delBtn = findAll(elements.studioMediaLibrary, (n) => n.tagName === 'BUTTON' && n.textContent === 'حذف')[0];
  assert.ok(delBtn);
  await delBtn.dispatch('click');
  assert.strictEqual(confirmMessages.length, 1);
  assert.ok(confirmMessages[0].includes('\u20661000508036.jpg\u2069'), confirmMessages[0]);

  console.log(JSON.stringify({ ok: true }));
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
        self.assertTrue(json.loads(proc.stdout.strip().splitlines()[-1])["ok"])


if __name__ == "__main__":
    unittest.main()
