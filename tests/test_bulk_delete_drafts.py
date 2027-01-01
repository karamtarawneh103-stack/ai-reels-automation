"""Tests for bulk draft selection and sequential bulk delete on #drafts."""
from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_HTML = ROOT / "control_api" / "dashboard.html"
DRAFTS_JS = ROOT / "control_api" / "static" / "js" / "studio_drafts.js"
COMPOSER_JS = ROOT / "control_api" / "static" / "js" / "studio_composer.js"
DRAFTS_SCREEN_JS = ROOT / "control_api" / "static" / "js" / "drafts_screen.js"


class BulkDeleteDraftsTests(unittest.TestCase):
    def test_dashboard_exposes_bulk_controls(self):
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        self.assertIn('id="draftsBulkBar"', html)
        self.assertIn('id="draftsSelectAll"', html)
        self.assertIn('id="draftsBulkDelete"', html)
        self.assertIn("تحديد الكل", html)
        self.assertIn("حذف المحدد (0)", html)

    def test_bulk_select_filtered_and_sequential_delete_200_404_500(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function makeEl(id, tag = 'div') {
  const el = {
    id, tagName: tag.toUpperCase(), value: '', textContent: '', innerHTML: '',
    hidden: false, disabled: false, checked: false, indeterminate: false,
    type: '', name: '', className: '', dataset: {}, style: {},
    children: [], listeners: {}, attributes: {},
    classList: {
      _s: new Set(),
      add(...c) { c.forEach((x) => this._s.add(x)); },
      remove(...c) { c.forEach((x) => this._s.delete(x)); },
      toggle(c, f) { if (f === undefined) { if (this._s.has(c)) this._s.delete(c); else this._s.add(c); } else if (f) this._s.add(c); else this._s.delete(c); },
      contains(c) { return this._s.has(c); },
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] ?? null; },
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
  return el;
}

const ids = [
  'draftsBulkBar', 'draftsSelectAll', 'draftsBulkDelete', 'draftsGrid',
  'draftsResultsMeta', 'draftsError', 'draftsPagination', 'draftsPageInfo',
  'draftsPrevPage', 'draftsNextPage', 'draftsLoadMore', 'draftsSearch',
  'draftsPlatformFilter', 'draftsStatusFilter', 'draftsSort', 'draftsNewBtn',
  'draftsCountAll', 'draftsCountDraft', 'draftsCountScheduled',
  'draftsCountPendingApproval', 'draftsCountReady', 'draftsCountLocal',
  'studioMasterText', 'studioDraftTitle', 'studioScheduleFor', 'studioDeleteDraft',
  'studioPreflight', 'studioSaveState', 'studioPreflightResult', 'studioPreview',
  'studioCapabilities', 'studioMediaType', 'studioMediaUrl', 'studioMediaMime',
  'studioMediaSize', 'studioMediaDuration', 'studioMediaAspect', 'studioMediaItems',
  'studioMediaState', 'studioMediaUpload', 'studioNewDraft', 'studioSaveDraft',
  'studioExportDrafts', 'studioImportDrafts', 'studioYoutubeChannel',
  'studioYoutubeTitle', 'studioYoutubeDescription', 'studioYoutubeTags',
  'studioYoutubePrivacy', 'studioYoutubeShort', 'studioFacebookMessage',
  'studioFacebookType', 'studioFacebookLink', 'studioFacebookComment',
  'studioInstagramCaption', 'studioInstagramType', 'studioInstagramTags',
  'studioInstagramCover', 'studioMasterCount', 'studioMasterLimitNote',
];
const elements = {};
ids.forEach((id) => { elements[id] = makeEl(id); });
elements.draftsSelectAll.type = 'checkbox';
elements.draftsPlatformFilter.value = 'all';
elements.draftsStatusFilter.value = 'all';
elements.draftsSort.value = 'updated_desc';

const store = {};
const confirmCalls = [];
const notifyCalls = [];
const deleteCalls = [];
let inFlightDeletes = 0;
let maxConcurrentDeletes = 0;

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
  htConfirm: async (msg, opts) => {
    confirmCalls.push({ msg, opts });
    return true;
  },
  htNotify: (msg, opts) => {
    notifyCalls.push({ msg, opts });
  },
  fetch: async (url, opts = {}) => {
    if (opts.method === 'DELETE' && url.startsWith('/api/v1/studio/drafts/')) {
      inFlightDeletes += 1;
      maxConcurrentDeletes = Math.max(maxConcurrentDeletes, inFlightDeletes);
      deleteCalls.push(url);
      await new Promise((r) => setTimeout(r, 5));
      inFlightDeletes -= 1;
      if (url.endsWith('/d-200')) return { ok: true, status: 200, json: async () => ({ archived: true }) };
      if (url.endsWith('/d-404')) return { ok: false, status: 404, json: async () => ({ detail: 'not found' }) };
      if (url.endsWith('/d-500')) return { ok: false, status: 500, json: async () => ({ detail: 'server err' }) };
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

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox); // studio_drafts
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox); // studio_composer
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), sandbox); // drafts_screen

(async () => {
  sandbox.HTStudioComposer.setUser('owner-1', 'tok-1', async () => ({ access_token: 'tok-1' }));
  sandbox.HTStudioDrafts.mergeRemote([
    { id: 'd-200', title: 'مسودة 1', updated_at: '2027-01-01T01:00:00Z', payload: { target_platforms: ['facebook'], media: { media_type: 'none', has_public_url: false }, master_text: 'a' } },
    { id: 'd-404', title: 'مسودة 2', updated_at: '2027-01-01T02:00:00Z', payload: { target_platforms: ['facebook'], media: { media_type: 'none', has_public_url: false }, master_text: 'b' } },
    { id: 'd-500', title: 'مسودة 3', updated_at: '2027-01-01T03:00:00Z', payload: { target_platforms: ['facebook'], media: { media_type: 'none', has_public_url: false }, master_text: 'c' } },
    { id: 'd-yt',  title: 'مسودة يوتيوب', updated_at: '2027-01-01T04:00:00Z', payload: { target_platforms: ['youtube'], media: { media_type: 'none', has_public_url: false }, master_text: 'd' } },
  ]);

  // Filter to facebook only -> 3 visible drafts (d-yt excluded).
  elements.draftsPlatformFilter.value = 'facebook';
  await elements.draftsPlatformFilter.dispatch('change');
  assert.strictEqual(elements.draftsGrid.children.length, 3);
  assert.strictEqual(elements.draftsBulkDelete.textContent, 'حذف المحدد (0)');
  assert.strictEqual(elements.draftsBulkDelete.disabled, true);

  // Select all visible (filtered) drafts -> selects 3, NOT d-yt.
  elements.draftsSelectAll.checked = true;
  await elements.draftsSelectAll.dispatch('change');
  assert.strictEqual(elements.draftsBulkDelete.textContent, 'حذف المحدد (3)');
  assert.strictEqual(elements.draftsBulkDelete.disabled, false);

  // Trigger bulk delete.
  await elements.draftsBulkDelete.dispatch('click');
  await new Promise((r) => setTimeout(r, 80));

  // Exactly ONE confirmation mentioning the count 3.
  assert.strictEqual(confirmCalls.length, 1);
  assert.ok(confirmCalls[0].msg.includes('3'), confirmCalls[0].msg);

  // Sequential DELETE calls only (never concurrent), only the 3 filtered drafts.
  assert.strictEqual(maxConcurrentDeletes, 1);
  assert.strictEqual(deleteCalls.length, 3);
  assert.ok(!deleteCalls.some((u) => u.includes('d-yt')));

  // d-200 and d-404 removed; d-500 and d-yt remain.
  const remainingIds = sandbox.HTStudioDrafts.list().map((r) => r.id).sort();
  assert.deepStrictEqual([...remainingIds], ['d-500', 'd-yt']);

  // Single summary notification reporting 2 deleted and 1 failed.
  assert.strictEqual(notifyCalls.length, 1);
  assert.ok(notifyCalls[0].msg.includes('2') && notifyCalls[0].msg.includes('1'), notifyCalls[0].msg);

  console.log(JSON.stringify({ ok: true, remainingIds, notify: notifyCalls[0].msg }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", script, str(DRAFTS_JS), str(COMPOSER_JS), str(DRAFTS_SCREEN_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
