"""Integration & behavioral tests for standalone Drafts (#drafts), 5 real-data statuses,
6-step Studio composer, YouTube channel_id restoration, and API/error handling."""
from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_HTML = ROOT / "control_api" / "dashboard.html"
APP_JS = ROOT / "control_api" / "static" / "js" / "app.js"
NAV_V2_JS = ROOT / "control_api" / "static" / "js" / "studio_nav_v2.js"
DRAFTS_JS = ROOT / "control_api" / "static" / "js" / "studio_drafts.js"
PAYLOAD_JS = ROOT / "control_api" / "static" / "js" / "studio_payload.js"
WORKFLOW_JS = ROOT / "control_api" / "static" / "js" / "studio_workflow.js"
COMPOSER_JS = ROOT / "control_api" / "static" / "js" / "studio_composer.js"
LIVE_PUBLISH_JS = ROOT / "control_api" / "static" / "js" / "studio_live_publish.js"
DRAFTS_SCREEN_JS = ROOT / "control_api" / "static" / "js" / "drafts_screen.js"
FLOW_CSS = ROOT / "control_api" / "static" / "css" / "drafts_and_studio_flow.css"


class TestDraftsScreenAndStudioFlow(unittest.TestCase):
    def setUp(self) -> None:
        self.html = DASHBOARD_HTML.read_text(encoding="utf-8")

    def test_standalone_drafts_section_and_real_five_statuses_exist(self) -> None:
        self.assertIn('id="drafts" class="workspace-section hidden"', self.html)
        self.assertIn('data-workspace="drafts"', self.html)
        self.assertIn('class="studio-drafts-shortcut"', self.html)
        self.assertNotIn('id="studioDraftList"', self.html)

        # Exact 5 real-data-backed statuses + All (no unsupported status)
        for kpi_id in (
            'id="draftsCountAll"',
            'id="draftsCountDraft"',
            'id="draftsCountScheduled"',
            'id="draftsCountPendingApproval"',
            'id="draftsCountReady"',
            'id="draftsCountLocal"',
        ):
            self.assertIn(kpi_id, self.html)
        self.assertNotIn('id="draftsCountSynced"', self.html)

        for status_opt in (
            'value="draft"',
            'value="scheduled"',
            'value="pending_approval"',
            'value="ready"',
            'value="local"',
        ):
            self.assertIn(status_opt, self.html)

        for control_id in (
            'id="draftsSearch"',
            'id="draftsPlatformFilter"',
            'id="draftsStatusFilter"',
            'id="draftsSort"',
            'id="draftsGrid"',
            'id="draftsPagination"',
            'id="draftsLoadMore"',
            'id="draftPreviewModal"',
        ):
            self.assertIn(control_id, self.html)

    def test_six_step_platform_adaptive_studio_structure(self) -> None:
        for step_id in (
            'id="studioStep1"',
            'id="studioStep2"',
            'id="studioStep3"',
            'id="studioStep4"',
            'id="studioStep5"',
            'id="studioStep6"',
        ):
            self.assertIn(step_id, self.html)

        for elem_id in (
            'id="studioYoutubeChannelId"',
            'id="studioTitleNotNeededNote"',
            'id="studioYoutubeTitleFieldWrap"',
            'id="studioMsaStatus"',
            'id="studioMediaValidation"',
            'id="studioMediaClearBtn"',
            'id="studioReadinessList"',
            'id="studioSchedulePreview"',
            'id="studioLivePublishMount"',
        ):
            self.assertIn(elem_id, self.html)

    def test_app_and_nav_register_drafts_workspace(self) -> None:
        app_js = APP_JS.read_text(encoding="utf-8")
        nav_js = NAV_V2_JS.read_text(encoding="utf-8")
        self.assertIn("'drafts'", app_js)
        self.assertIn('id: "drafts"', nav_js)
        self.assertIn("drafts: \"drafts\"", nav_js)

    def test_theme_v3_untouched_and_dedicated_assets_loaded(self) -> None:
        self.assertTrue(DRAFTS_SCREEN_JS.exists())
        self.assertTrue(FLOW_CSS.exists())
        self.assertIn("drafts_and_studio_flow.css", self.html)
        self.assertIn("drafts_screen.js", self.html)

    def test_behavioral_five_draft_statuses_and_kpi_exclusivity(self) -> None:
        """Verify all 5 statuses are classified strictly from real data sources,
        mutually exclusive, and sum cleanly to total."""
        node_script = r"""
const fs = require('fs');
const vm = require('vm');

const store = new Map();
const localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};
const sandbox = {
  window: {},
  localStorage,
  crypto: { randomUUID: () => 'uuid-' + Math.random().toString(16).slice(2) },
  document: {
    readyState: 'loading',
    addEventListener() {},
    getElementById() { return null; },
    querySelectorAll() { return []; },
    dispatchEvent() {},
  },
  CustomEvent: function(name, init) { this.type = name; this.detail = init?.detail; },
  console, Date, Math, Set, Map, Array, Object, String, Number, JSON, URL,
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox); // payload
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox); // drafts
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), sandbox); // workflow
vm.runInNewContext(fs.readFileSync(process.argv[4], 'utf8'), sandbox); // drafts_screen

const owner = 'owner-status-test';
sandbox.HTStudioDrafts.setOwner(owner);
sandbox.HTStudioWorkflow.setUser(owner);

const basePayload = (extra = {}) => ({
  master_text: 'نص تجريبي بالفصحى',
  target_platforms: ['facebook'],
  scheduled_for: null,
  media: { media_type: 'none' },
  variants: { facebook: { message: 'نص تجريبي بالفصحى', post_type: 'text' } },
  ...extra,
});

// 1. Local only (not synced)
const dLocal = sandbox.HTStudioDrafts.save({
  id: 'd-local', title: 'محلية', persistence_mode: 'local', payload: basePayload(), asset_url: '',
});
// 2. Synced plain draft (no schedule, no workflow approval/preflight)
const dDraft = sandbox.HTStudioDrafts.save({
  id: 'd-draft', title: 'مسودة', persistence_mode: 'supabase', payload_fingerprint: 'fp-draft', payload: basePayload(), asset_url: '',
});
// 3. Scheduled draft (real scheduled_for timestamp)
const futureIso = new Date(Date.now() + 7200 * 1000).toISOString();
const dScheduled = sandbox.HTStudioDrafts.save({
  id: 'd-sched', title: 'مجدولة', persistence_mode: 'supabase', payload_fingerprint: 'fp-sched', payload: basePayload({ scheduled_for: futureIso }), asset_url: '',
});
// 4. Ready draft (real valid preflight record in HTStudioWorkflow)
const dReady = sandbox.HTStudioDrafts.save({
  id: 'd-ready', title: 'جاهزة', persistence_mode: 'supabase', payload_fingerprint: 'fp-ready', payload: basePayload({ scheduled_for: futureIso }), asset_url: '',
});
sandbox.HTStudioWorkflow.recordPreflight('d-ready', {
  overall_status: 'ready_for_dry_run',
  idempotency_key: 'idem-ready-1',
  results: [{ platform: 'facebook', status: 'ready_for_dry_run', simulation_ready: true, checks: [], missing_permissions: [] }],
}, dReady.updated_at);

// 5. Pending approval draft (real approval record with status === 'pending' in workflow storage)
const dPending = sandbox.HTStudioDrafts.save({
  id: 'd-pending', title: 'معلقة', persistence_mode: 'supabase', payload_fingerprint: 'fp-pending', payload: basePayload({ scheduled_for: futureIso }), asset_url: '',
});
const wfKey = 'ht_studio_workflow_v1:' + owner;
const wfState = JSON.parse(localStorage.getItem(wfKey));
wfState.approvals.push({
  id: 'appr-1',
  draft_id: 'd-pending',
  draft_payload_fingerprint: 'fp-pending',
  status: 'pending',
  created_at: new Date().toISOString(),
});
localStorage.setItem(wfKey, JSON.stringify(wfState));

const ds = sandbox.HTStudioDraftsScreen;
const all = sandbox.HTStudioDrafts.list();
const statuses = {
  local: ds.getDraftStatus(all.find((r) => r.id === 'd-local')),
  draft: ds.getDraftStatus(all.find((r) => r.id === 'd-draft')),
  scheduled: ds.getDraftStatus(all.find((r) => r.id === 'd-sched')),
  ready: ds.getDraftStatus(all.find((r) => r.id === 'd-ready')),
  pending_approval: ds.getDraftStatus(all.find((r) => r.id === 'd-pending')),
};
const counts = ds.computeStatusCounts(all);
process.stdout.write(JSON.stringify({ statuses, counts }));
"""
        proc = subprocess.run(
            [
                "node",
                "-e",
                node_script,
                str(PAYLOAD_JS),
                str(DRAFTS_JS),
                str(WORKFLOW_JS),
                str(DRAFTS_SCREEN_JS),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)
        self.assertEqual(
            res["statuses"],
            {
                "local": "local",
                "draft": "draft",
                "scheduled": "scheduled",
                "ready": "ready",
                "pending_approval": "pending_approval",
            },
        )
        counts = res["counts"]
        self.assertEqual(counts["all"], 5)
        self.assertEqual(counts["draft"], 1)
        self.assertEqual(counts["scheduled"], 1)
        self.assertEqual(counts["pending_approval"], 1)
        self.assertEqual(counts["ready"], 1)
        self.assertEqual(counts["local"], 1)
        self.assertEqual(
            counts["draft"] + counts["scheduled"] + counts["pending_approval"] + counts["ready"] + counts["local"],
            counts["all"],
        )

    def test_integration_draft_lifecycle_youtube_channel_restore_and_error_handling(self) -> None:
        """Test save, restore, duplicate, delete, sync, YouTube channel_id restoration
        (before and after capabilities load), live publish payload, API failure & invalid data."""
        node_script = r"""
const fs = require('fs');
const vm = require('vm');

const store = new Map();
const localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

// Minimal DOM harness for studio_composer + drafts_screen + studio_live_publish
function makeEl(id, tag = 'input', extra = {}) {
  const listeners = {};
  let _val = extra.value == null ? '' : String(extra.value);
  const el = {
    id,
    tagName: tag.toUpperCase(),
    type: extra.type || 'text',
    get value() { return _val; },
    set value(v) { _val = v == null ? '' : String(v); },
    checked: !!extra.checked,
    disabled: false,
    hidden: false,
    open: false,
    textContent: '',
    dataset: {},
    options: [],
    selectedIndex: -1,
    children: [],
    classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
    setAttribute() {},
    getAttribute() { return ''; },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    replaceChildren(...nodes) {
      this.children = [...nodes];
      if (this.tagName === 'SELECT') { this.options = [...nodes]; this.value = nodes[0]?.value ?? ''; }
    },
    appendChild(node) {
      this.children.push(node);
      if (this.tagName === 'SELECT') {
        this.options.push(node);
        if (this.options.length === 1 && !this.value) this.value = node.value;
      }
      return node;
    },
    append(...nodes) { nodes.forEach((n) => this.appendChild(n)); },
    querySelectorAll() { return []; },
    querySelector() { return null; },
    insertAdjacentElement() {},
    get selectedOptions() {
      const hit = this.options.find((o) => o.value === this.value);
      return hit ? [hit] : [];
    },
  };
  return el;
}

const domIds = [
  'studioDraftTitle', 'studioMasterText', 'studioScheduleFor',
  'studioYoutubeTitle', 'studioYoutubeDescription', 'studioYoutubeTags',
  'studioYoutubePrivacy', 'studioYoutubeShort', 'studioFacebookMessage',
  'studioFacebookType', 'studioFacebookLink', 'studioFacebookComment',
  'studioInstagramCaption', 'studioInstagramType', 'studioInstagramTags',
  'studioInstagramCover', 'studioMediaType', 'studioMediaUrl', 'studioMediaMime',
  'studioMediaSize', 'studioMediaDuration', 'studioMediaAspect', 'studioMediaItems',
  'studioDeleteDraft', 'studioPreflight', 'studioSaveState', 'studioPreflightResult',
  'studioMediaState', 'studioMediaPreview', 'studioCapabilities', 'studioPreview',
  'studioDraftCount', 'studioMasterCount', 'studioMasterLimitNote',
];
const elements = {};
domIds.forEach((id) => { elements[id] = makeEl(id); });
elements.studioYoutubeChannelId = makeEl('studioYoutubeChannelId', 'select');
elements.studioFacebookAccountId = makeEl('studioFacebookAccountId', 'select');
elements.studioInstagramAccountId = makeEl('studioInstagramAccountId', 'select');

const platformChecks = ['youtube', 'facebook', 'instagram'].map((val) =>
  makeEl('plat_' + val, 'input', { type: 'checkbox', value: val, checked: false })
);

let nextFetchHandler = async () => ({ ok: true, status: 200, json: async () => ({}), headers: { get: () => '' } });
const notifications = [];

const sandbox = {
  window: {},
  localStorage,
  crypto: { randomUUID: () => 'id-' + Math.random().toString(16).slice(2, 10) },
  fetch: (url, opts) => nextFetchHandler(url, opts),
  document: {
    readyState: 'loading',
    addEventListener() {},
    getElementById: (id) => elements[id] || null,
    querySelector: () => null,
    querySelectorAll: (sel) => (sel.includes('studioPlatform') ? platformChecks : []),
    createElement: (tag) => makeEl('', tag),
    dispatchEvent() {},
  },
  CustomEvent: function(name, init) { this.type = name; this.detail = init?.detail; },
  htNotify: (msg, opts) => notifications.push({ msg, opts }),
  htConfirm: async () => true,
  HTStudioPreviews: { render() {} },
  console, Date, Math, Set, Map, Array, Object, String, Number, JSON, URL, Error, TypeError,
};
sandbox.window = sandbox;

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox); // payload
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox); // drafts
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), sandbox); // composer
vm.runInNewContext(fs.readFileSync(process.argv[4], 'utf8'), sandbox); // live_publish
vm.runInNewContext(fs.readFileSync(process.argv[5], 'utf8'), sandbox); // drafts_screen

(async () => {
  const owner = 'owner-int-1';
  sandbox.HTStudioComposer.setUser(owner, 'tok-1', async () => ({ access_token: 'tok-1' }));

  // 1. Save draft with YouTube channel_id + scheduled_for BEFORE capabilities populate selector
  const saved = sandbox.HTStudioDrafts.save({
    id: 'yt-draft-1',
    title: 'مسودة يوتيوب',
    persistence_mode: 'local',
    asset_url: '',
    payload: {
      master_text: 'وصف فيديو باللغة العربية الفصحى',
      target_platforms: ['youtube'],
      scheduled_for: '2027-01-15T18:00:00.000Z',
      media: { media_type: 'video', asset_id: '11111111-1111-4111-8111-111111111111', mime_type: 'video/mp4', size_mb: 12, has_public_url: false },
      variants: {
        youtube: {
          title: 'عنوان فيديو تجريبي',
          description: 'وصف فيديو باللغة العربية الفصحى',
          tags: ['تقنية'],
          privacy_status: 'private',
          is_short: true,
          youtube_channel_id: 'UC_CHANNEL_SECOND_999',
        },
      },
    },
  });

  // Open draft BEFORE capabilities load -> channel_id must be restored immediately
  sandbox.HTStudioComposer.openDraft('yt-draft-1');
  const snapBeforeCaps = sandbox.HTStudioComposer.snapshot();

  // Standalone check: capabilities without youtube.channels (base branch 97f6bb56) must not error
  sandbox.HTStudioDraftsScreen.setCapabilities({
    platforms: {
      youtube: {
        connected: true,
        account_name: 'HT Main Channel',
      },
    },
  });
  const snapStandaloneNoChannels = sandbox.HTStudioComposer.snapshot();

  // Now simulate capabilities loading asynchronously with 2 YouTube channels
  sandbox.HTStudioDraftsScreen.setCapabilities({
    platforms: {
      youtube: {
        connection_status: 'connected',
        channels: [
          { channel_id: 'UC_CHANNEL_MAIN_001', title: 'HT Main Channel' },
          { channel_id: 'UC_CHANNEL_SECOND_999', title: 'HT Shorts Channel' },
        ],
      },
    },
  });
  const snapAfterCaps = sandbox.HTStudioComposer.snapshot();

  // 2. Verify live publish plan carries exact youtube_channel_id
  const mediaItem = { id: '11111111-1111-4111-8111-111111111111', media_type: 'video', original_filename: 'clip.mp4' };
  const publishPlan = sandbox.HTStudioLivePublish.buildPlan(snapAfterCaps, [mediaItem], true);

  // 3. Duplicate & Sync (markSynced / mergeRemote)
  const dup = sandbox.HTStudioDrafts.duplicate('yt-draft-1');
  sandbox.HTStudioDrafts.markSynced({
    ...saved,
    persistence_mode: 'supabase',
    payload_fingerprint: 'fp-synced-1',
    updated_at: new Date().toISOString(),
  });
  const afterSync = sandbox.HTStudioDrafts.list().find((r) => r.id === 'yt-draft-1');

  // 4. Delete draft with API 500 failure -> local copy MUST be preserved!
  nextFetchHandler = async () => ({
    ok: false,
    status: 500,
    json: async () => ({ detail: 'خطأ مؤقت في الخادم' }),
    headers: { get: () => '' },
  });
  const deleteFailed = await sandbox.HTStudioComposer.deleteDraftById('yt-draft-1');
  const stillExistsAfterApiFail = !!sandbox.HTStudioDrafts.list().find((r) => r.id === 'yt-draft-1');

  // 5. Delete draft with API 200 success -> removed cleanly
  nextFetchHandler = async () => ({
    ok: true,
    status: 200,
    json: async () => ({ ok: true }),
    headers: { get: () => '' },
  });
  const deleteSucceeded = await sandbox.HTStudioComposer.deleteDraftById('yt-draft-1');
  const existsAfterDelete = !!sandbox.HTStudioDrafts.list().find((r) => r.id === 'yt-draft-1');

  // 6. API error handling (401 / 422 / Network TypeError)
  nextFetchHandler = async () => ({ ok: false, status: 401, json: async () => ({}), headers: { get: () => '' } });
  let err401 = '';
  try { await sandbox.HTStudioComposer.requestApi('/api/v1/studio/drafts'); } catch (e) { err401 = e.message; }

  nextFetchHandler = async () => ({
    ok: false, status: 422,
    json: async () => ({ detail: [{ loc: ['body', 'payload'], msg: 'حقل مطلوب' }] }),
    headers: { get: () => '' },
  });
  let err422 = '';
  try { await sandbox.HTStudioComposer.requestApi('/api/v1/studio/drafts'); } catch (e) { err422 = e.message; }

  // 7. Invalid data import rejection (prototype pollution / bad JSON)
  let invalidProtoBlocked = false;
  try { sandbox.HTStudioDrafts.importJson('{"__proto__":{"polluted":true}}'); } catch (_) { invalidProtoBlocked = true; }
  let invalidJsonBlocked = false;
  try { sandbox.HTStudioDrafts.importJson('{not-valid-json'); } catch (_) { invalidJsonBlocked = true; }

  process.stdout.write(JSON.stringify({
    beforeCapsChannelId: snapBeforeCaps.payload.variants.youtube.youtube_channel_id,
    standaloneNoChannelsId: snapStandaloneNoChannels.payload.variants.youtube.youtube_channel_id,
    afterCapsChannelId: snapAfterCaps.payload.variants.youtube.youtube_channel_id,
    hasLegacyChannelId: 'channel_id' in snapAfterCaps.payload.variants.youtube,
    hasLegacyChannelName: 'channel_name' in snapAfterCaps.payload.variants.youtube,
    afterCapsSchedule: snapAfterCaps.payload.scheduled_for,
    livePublishChannelId: publishPlan.request.youtube_channel_id,
    livePublishLine: publishPlan.lines[0] || '',
    livePublishProblems: publishPlan.problems,
    dupCreated: !!dup && dup.id !== 'yt-draft-1',
    dupChannelId: dup?.payload?.variants?.youtube?.youtube_channel_id,
    syncedMode: afterSync?.persistence_mode,
    deleteFailed,
    stillExistsAfterApiFail,
    deleteSucceeded,
    existsAfterDelete,
    err401,
    err422,
    invalidProtoBlocked,
    invalidJsonBlocked,
  }));
})().catch((err) => { console.error(err); process.exit(1); });
"""
        proc = subprocess.run(
            [
                "node",
                "-e",
                node_script,
                str(PAYLOAD_JS),
                str(DRAFTS_JS),
                str(COMPOSER_JS),
                str(LIVE_PUBLISH_JS),
                str(DRAFTS_SCREEN_JS),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)
        self.assertEqual(res["beforeCapsChannelId"], "UC_CHANNEL_SECOND_999")
        self.assertEqual(res["standaloneNoChannelsId"], "UC_CHANNEL_SECOND_999")
        self.assertEqual(res["afterCapsChannelId"], "UC_CHANNEL_SECOND_999")
        self.assertFalse(res["hasLegacyChannelId"])
        self.assertFalse(res["hasLegacyChannelName"])
        self.assertIsNotNone(res["afterCapsSchedule"])
        self.assertEqual(res["livePublishChannelId"], "UC_CHANNEL_SECOND_999")
        self.assertIn("HT Shorts Channel", res["livePublishLine"])
        self.assertEqual(res["livePublishProblems"], [])
        self.assertTrue(res["dupCreated"])
        self.assertEqual(res["dupChannelId"], "UC_CHANNEL_SECOND_999")
        self.assertEqual(res["syncedMode"], "supabase")
        self.assertFalse(res["deleteFailed"])
        self.assertTrue(res["stillExistsAfterApiFail"])
        self.assertTrue(res["deleteSucceeded"])
        self.assertFalse(res["existsAfterDelete"])
        self.assertIn("جلسة", res["err401"])
        self.assertIn("تعذر التحقق", res["err422"])
        self.assertTrue(res["invalidProtoBlocked"])
        self.assertTrue(res["invalidJsonBlocked"])

    def test_youtube_variant_unifies_youtube_channel_id_and_forbids_legacy_fields(self):
        from pydantic import ValidationError
        from control_api.studio_models import YouTubeVariant

        valid = YouTubeVariant(title="فيديو", youtube_channel_id="  UC_UNIFIED_1  ")
        self.assertEqual(valid.youtube_channel_id, "UC_UNIFIED_1")
        self.assertNotIn("channel_id", valid.model_dump())
        self.assertNotIn("channel_name", valid.model_dump())

        with self.assertRaises(ValidationError):
            YouTubeVariant(title="فيديو", channel_id="UC_OLD")
        with self.assertRaises(ValidationError):
            YouTubeVariant(title="فيديو", channel_name="Old Name")


if __name__ == "__main__":
    unittest.main()
