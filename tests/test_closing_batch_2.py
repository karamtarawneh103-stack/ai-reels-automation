import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_HTML = ROOT / "control_api" / "dashboard.html"
APP_CSS = ROOT / "control_api" / "static" / "css" / "app.css"
THEME_V3_CSS = ROOT / "control_api" / "static" / "css" / "theme_v3.css"
STUDIO_DATE_JS = ROOT / "control_api" / "static" / "js" / "studio_date.js"
STUDIO_COMPOSER_JS = ROOT / "control_api" / "static" / "js" / "studio_composer.js"
DRAFTS_SCREEN_JS = ROOT / "control_api" / "static" / "js" / "drafts_screen.js"
STUDIO_WORKFLOW_JS = ROOT / "control_api" / "static" / "js" / "studio_workflow.js"
STUDIO_ANALYTICS_JS = ROOT / "control_api" / "static" / "js" / "studio_analytics.js"
RUNTIME_HEALTH_JS = ROOT / "control_api" / "static" / "js" / "runtime_health.js"


def run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(ROOT),
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node script failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout.strip())


class ClosingBatch2Tests(unittest.TestCase):
    def test_dashboard_wiring_and_datetime_cleanup(self):
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        css = APP_CSS.read_text(encoding="utf-8")

        self.assertIn('<script src="/static/js/studio_date.js?v=2"></script>', html)
        self.assertLess(
            html.index("studio_date.js?v=2"),
            html.index("studio_drafts.js?v=10"),
        )
        self.assertIn("theme_v3.css?v=7", html)
        self.assertIn("studio_composer.js?v=38", html)
        self.assertIn("drafts_screen.js?v=5", html)
        self.assertIn("studio_workflow.js?v=29", html)
        self.assertIn("studio_analytics.js?v=4", html)
        self.assertNotIn('type="datetime-local"', html)
        self.assertNotIn(".datetime-input", css)
        self.assertIn('<input id="studioScheduleFor" type="hidden">', html)
        for elem_id in (
            "studioScheduleDay",
            "studioScheduleMonth",
            "studioScheduleYear",
            "studioScheduleTime",
            "studioScheduleYoutubeNote",
            "studioScheduleResult",
        ):
            self.assertIn(f'id="{elem_id}"', html)

    def test_studio_date_formatting_and_amman_conversion(self):
        script = f"""
const fs = require('fs');
const vm = require('vm');
const sandbox = {{ window: {{}} }};
sandbox.globalThis = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(str(STUDIO_DATE_JS))}, 'utf8'), sandbox);
const D = sandbox.window.HTStudioDate;
const out = {{
  fmtPm: D.format('2026-12-30T14:00:00.000Z'),
  fmtAm: D.format('2027-01-02T06:00:00.000Z'),
  fmtMidnight: D.format('2027-01-01T21:00:00.000Z'),
  fmtDate: D.formatDate('2026-12-30T14:00:00.000Z'),
  fmtTime: D.formatTime('2026-12-30T14:00:00.000Z'),
  fmtSlot: D.formatSlotTime('17:00'),
  fmtEmpty: D.format(''),
  fmtInvalid: D.format('not-a-date'),
  toIso: D.ammanLocalToIso('2027-01-02T09:00'),
  toIsoInvalid: D.ammanLocalToIso('2027-02-31T09:00'),
  toLocal: D.isoToAmmanLocal('2027-01-02T06:00:00.000Z'),
  toLocalInvalid: D.isoToAmmanLocal('invalid'),
}};
console.log(JSON.stringify(out));
"""
        res = run_node(script)
        self.assertEqual(res["fmtPm"], "\u206630/12/2026\u2069 · \u20675:00 م\u2069")
        self.assertEqual(res["fmtAm"], "\u206602/01/2027\u2069 · \u20679:00 ص\u2069")
        self.assertEqual(res["fmtMidnight"], "\u206602/01/2027\u2069 · \u206712:00 ص\u2069")
        self.assertEqual(res["fmtDate"], "\u206630/12/2026\u2069")
        self.assertEqual(res["fmtTime"], "\u20675:00 م\u2069")
        self.assertEqual(res["fmtSlot"], "\u20675:00 م\u2069")
        self.assertEqual(res["fmtEmpty"], "—")
        self.assertEqual(res["fmtInvalid"], "—")
        self.assertEqual(res["toIso"], "2027-01-02T06:00:00.000Z")
        self.assertIsNone(res["toIsoInvalid"])
        self.assertEqual(res["toLocal"], "2027-01-02T09:00")
        self.assertEqual(res["toLocalInvalid"], "")

    def test_schedule_picker_slots_intersection_weekdays_loading_and_save_pipeline(self):
        script = f"""
const fs = require('fs');
const vm = require('vm');

function makeEl(id, tag = 'div') {{
  const el = {{
    id,
    tagName: tag.toUpperCase(),
    value: '',
    textContent: '',
    className: '',
    hidden: false,
    disabled: false,
    checked: false,
    dataset: {{}},
    options: [],
    children: [],
    listeners: {{}},
    classList: {{
      toggle() {{}},
      add() {{}},
      remove() {{}},
    }},
    addEventListener(type, fn) {{
      (this.listeners[type] ||= []).push(fn);
    }},
    setAttribute() {{}},
    focus() {{}},
    appendChild(child) {{
      this.children.push(child);
      if (this.tagName === 'SELECT') this.options.push(child);
      return child;
    }},
    append(...nodes) {{
      nodes.forEach((n) => this.appendChild(n));
    }},
    replaceChildren(...nodes) {{
      this.children = [];
      if (this.tagName === 'SELECT') this.options = [];
      nodes.forEach((n) => this.appendChild(n));
    }},
  }};
  return el;
}}

const elements = {{}};
for (const [id, tag] of [
  ['studioScheduleDay', 'select'],
  ['studioScheduleMonth', 'select'],
  ['studioScheduleYear', 'select'],
  ['studioScheduleTime', 'select'],
  ['studioScheduleFor', 'input'],
  ['studioSchedulePreview', 'span'],
  ['studioScheduleYoutubeNote', 'div'],
  ['studioScheduleResult', 'div'],
  ['studioScheduleSaveBtn', 'button'],
]) {{
  elements[id] = makeEl(id, tag);
}}
elements.studioScheduleSaveBtn.textContent = 'حفظ الموعد وجدولة المسودة';

const platformInputs = [
  {{ value: 'facebook', checked: true }},
  {{ value: 'instagram', checked: false }},
  {{ value: 'youtube', checked: false }},
];

const docListeners = {{}};
const document = {{
  readyState: 'complete',
  getElementById: (id) => elements[id] || null,
  querySelector: () => null,
  querySelectorAll: (sel) => {{
    if (sel === 'input[name="studioPlatform"]:checked') return platformInputs.filter((p) => p.checked);
    return [];
  }},
  createElement: (tag) => makeEl('', tag),
  addEventListener: (type, fn) => ((docListeners[type] ||= []).push(fn)),
  dispatchEvent: (ev) => {{
    (docListeners[ev.type] || []).forEach((fn) => fn(ev));
    return true;
  }},
}};

const callLog = [];
let preflightReady = true;
let btnDisabledDuringSave = false;
let currentSchedules = [];
let approvalStatusToReturn = 'approved';
let scheduleModeToReturn = 'live';

const window = {{
  document,
  location: {{ hash: '#studio' }},
  HTStudioDrafts: {{ list: () => [] }},
  HTStudioWorkflow: {{
    remoteState: () => ({{ schedules: currentSchedules }}),
    scheduleModeForPlatforms: () => scheduleModeToReturn,
    async requestApproval(draftId) {{
      callLog.push(['requestApproval', draftId]);
      return {{ id: 'app-1', draft_id: draftId, status: approvalStatusToReturn }};
    }},
  }},
  HTStudioComposer: {{
    async saveDraft() {{
      btnDisabledDuringSave = elements.studioScheduleSaveBtn.disabled;
      callLog.push(['saveDraft']);
      return {{ ok: true, draft: {{ id: 'draft-42', persistence_mode: 'supabase' }} }};
    }},
    async runPreflight() {{
      callLog.push(['runPreflight']);
      if (preflightReady) {{
        return {{ ok: true, ready: true, report: {{ overall_status: 'ready_for_dry_run', results: [] }} }};
      }}
      return {{
        ok: true,
        ready: false,
        report: {{
          overall_status: 'blocked',
          results: [{{ platform: 'facebook', checks: [{{ severity: 'error', code: 'empty_text', message: 'النص فارغ' }}] }}],
        }},
      }};
    }},
  }},
}};

const sandbox = {{ window, document, CustomEvent: function(t) {{ this.type = t; }}, Date, Array, Set, Number, String, Boolean, Object, JSON, console }};
sandbox.globalThis = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(str(STUDIO_DATE_JS))}, 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync({json.dumps(str(DRAFTS_SCREEN_JS))}, 'utf8'), sandbox);

(async () => {{
  // 0. Before schedules load: single disabled loading option and save button disabled
  const nowMs = Date.parse('2027-01-02T07:00:00.000Z'); // Saturday 2027-01-02 10:00 Amman (pyWeekday = 5)
  window.HTStudioDraftsScreen.syncSchedulePicker({{ nowMs }});
  const unloadedOptions = elements.studioScheduleTime.options.map((o) => ({{ value: o.value, label: o.textContent, disabled: o.disabled }}));
  const unloadedBtnDisabled = elements.studioScheduleSaveBtn.disabled;

  // 1. Load schedules (with weekdays & different slots for FB vs IG)
  currentSchedules = [
    {{
      target_key: 'facebook_news_publish',
      enabled: true,
      execution_mode: 'live',
      schedule_slots: [
        {{ local_time: '09:00', weekdays: [0, 1, 2, 3, 4, 5, 6] }},
        {{ local_time: '17:00', weekdays: [0, 1, 2, 3, 4, 5, 6] }},
        {{ local_time: '21:00', weekdays: [5] }},
        {{ local_time: '23:00', weekdays: [0] }}, // Monday only, must not appear on Saturday (5)
      ],
    }},
    {{
      target_key: 'instagram_reels_publish',
      enabled: true,
      execution_mode: 'live',
      schedule_slots: [
        {{ local_time: '15:00', weekdays: [0, 1, 2, 3, 4, 5, 6] }},
        {{ local_time: '17:00', weekdays: [0, 1, 2, 3, 4, 5, 6] }},
      ],
    }},
  ];
  document.dispatchEvent(new sandbox.CustomEvent('htstudio:workflow-updated'));
  window.HTStudioDraftsScreen.syncSchedulePicker({{ nowMs }});
  const fbSlots = elements.studioScheduleTime.options.map((o) => ({{ value: o.value, label: o.textContent, disabled: o.disabled }}));
  const loadedBtnDisabled = elements.studioScheduleSaveBtn.disabled;
  const hiddenVal = elements.studioScheduleFor.value;

  // 2. Both Facebook + Instagram checked -> intersection only (17:00)
  platformInputs[1].checked = true;
  window.HTStudioDraftsScreen.syncSchedulePicker({{ nowMs }});
  const bothSlots = elements.studioScheduleTime.options.map((o) => o.value);
  platformInputs[1].checked = false;

  // 3. Old draft with past scheduled_for (2026-12-30T09:00) -> treated as unspecified, picks upcoming 2027-01-02T17:00
  elements.studioScheduleFor.value = '2026-12-30T09:00';
  window.HTStudioDraftsScreen.syncSchedulePicker({{ nowMs, fromHidden: true }});
  const pastDraftResolved = elements.studioScheduleFor.value;
  const pastDraftYear = elements.studioScheduleYear.value;

  // 4. YouTube note visibility
  platformInputs[2].checked = true;
  window.HTStudioDraftsScreen.syncSchedulePicker({{ nowMs }});
  const ytVisibleWithFb = !elements.studioScheduleYoutubeNote.hidden;
  platformInputs[2].checked = false;

  // 5a. Save pipeline: approved + live -> ok confirmation
  elements.studioScheduleFor.value = '2028-01-02T09:00';
  approvalStatusToReturn = 'approved';
  scheduleModeToReturn = 'live';
  const okLive = await window.HTStudioDraftsScreen.handleScheduleSave();
  const liveText = elements.studioScheduleResult.textContent;
  const liveClass = elements.studioScheduleResult.className;

  // 5b. Save pipeline: approved + dry_run -> warn simulation message
  approvalStatusToReturn = 'approved';
  scheduleModeToReturn = 'dry_run';
  const okDryRun = await window.HTStudioDraftsScreen.handleScheduleSave();
  const dryRunText = elements.studioScheduleResult.textContent;
  const dryRunClass = elements.studioScheduleResult.className;

  // 5c. Save pipeline: pending -> warn approval message
  approvalStatusToReturn = 'pending';
  scheduleModeToReturn = 'live';
  const okPending = await window.HTStudioDraftsScreen.handleScheduleSave();
  const pendingText = elements.studioScheduleResult.textContent;
  const pendingClass = elements.studioScheduleResult.className;

  // 5d. Preflight failure shows inline reason
  preflightReady = false;
  const okFail = await window.HTStudioDraftsScreen.handleScheduleSave();
  const failText = elements.studioScheduleResult.textContent;
  const failClass = elements.studioScheduleResult.className;

  console.log(JSON.stringify({{
    unloadedOptions,
    unloadedBtnDisabled,
    loadedBtnDisabled,
    fbSlots,
    bothSlots,
    hiddenVal,
    pastDraftResolved,
    pastDraftYear,
    ytVisibleWithFb,
    callLog,
    btnDisabledDuringSave,
    okLive,
    liveText,
    liveClass,
    okDryRun,
    dryRunText,
    dryRunClass,
    okPending,
    pendingText,
    pendingClass,
    okFail,
    failText,
    failClass,
  }}));
}})();
"""
        res = run_node(script)
        # Unloaded state
        self.assertEqual(len(res["unloadedOptions"]), 1)
        self.assertEqual(res["unloadedOptions"][0]["label"], "جارٍ تحميل أوقات النشر…")
        self.assertTrue(res["unloadedOptions"][0]["disabled"])
        self.assertTrue(res["unloadedBtnDisabled"])
        self.assertFalse(res["loadedBtnDisabled"])
        # Weekday filtering (23:00 Monday-only excluded on Saturday)
        self.assertEqual([o["value"] for o in res["fbSlots"]], ["09:00", "17:00", "21:00"])
        self.assertTrue(res["fbSlots"][0]["disabled"])
        self.assertFalse(res["fbSlots"][1]["disabled"])
        self.assertEqual(res["hiddenVal"], "2027-01-02T17:00")
        # Intersection for Facebook + Instagram
        self.assertEqual(res["bothSlots"], ["17:00"])
        # Past draft resolved to upcoming slot
        self.assertEqual(res["pastDraftResolved"], "2027-01-02T17:00")
        self.assertEqual(res["pastDraftYear"], "2027")
        self.assertTrue(res["ytVisibleWithFb"])
        self.assertTrue(res["btnDisabledDuringSave"])
        self.assertEqual(
            res["callLog"][:3],
            [["saveDraft"], ["runPreflight"], ["requestApproval", "draft-42"]],
        )
        # Approved + live
        self.assertTrue(res["okLive"])
        self.assertIn("تمت الجدولة: يُنشر على Facebook يوم", res["liveText"])
        self.assertIn("02/01/2028", res["liveText"])
        self.assertIn("9:00 ص", res["liveText"])
        self.assertIn("is-ok", res["liveClass"])
        # Approved + dry_run
        self.assertTrue(res["okDryRun"])
        self.assertEqual(
            res["dryRunText"],
            "تمت الجدولة في وضع المحاكاة: لن يُنشر فعلياً على Facebook. غيّر وضع الجدول إلى LIVE من «التقويم والجدولة» للنشر الحقيقي.",
        )
        self.assertIn("is-warn", res["dryRunClass"])
        # Pending
        self.assertTrue(res["okPending"])
        self.assertEqual(
            res["pendingText"],
            "حُفظ الموعد وأُنشئ طلب الموافقة: لن يُنشر على Facebook حتى تعتمده من شاشة «الموافقات».",
        )
        self.assertIn("is-warn", res["pendingClass"])
        # Preflight failure
        self.assertFalse(res["okFail"])
        self.assertIn("النص فارغ", res["failText"])
        self.assertIn("is-error", res["failClass"])

    def test_composer_preflight_asset_url_and_youtube_channel_key_order(self):
        src = STUDIO_COMPOSER_JS.read_text(encoding="utf-8")
        self.assertIn("(saved.asset_url||'')===(current.asset_url||'')", src)
        self.assertNotIn("youtube_channel_id:value('studioYoutubeChannel')||null", src)
        self.assertIn(
            "...(value('studioYoutubeChannel')?{youtube_channel_id:value('studioYoutubeChannel')}:{})",
            src,
        )

    def test_no_default_publish_slots_in_drafts_screen(self):
        src = DRAFTS_SCREEN_JS.read_text(encoding="utf-8")
        self.assertNotIn("DEFAULT_PUBLISH_SLOTS", src)

    def test_warm_gold_schedule_box_rules_in_theme_v3(self):
        css = THEME_V3_CSS.read_text(encoding="utf-8")
        self.assertIn(':root[data-ui="v3"] .studio-schedule-box', css)
        self.assertIn(':root[data-ui="v3"] .studio-tz-badge', css)
        self.assertIn(':root[data-ui="v3"] .studio-schedule-result.is-ok', css)
        self.assertIn(':root[data-ui="v3"] .studio-schedule-result.is-warn', css)
        self.assertIn(':root[data-ui="v3"] .studio-schedule-result.is-error', css)

    def test_workflow_calendar_latn_and_analytics_uses_studio_date(self):
        workflow_src = STUDIO_WORKFLOW_JS.read_text(encoding="utf-8")
        self.assertNotIn("تأكيد اعتماد هذه المسودة للانتقال إلى محاكاة خلفية فقط؟ لن يتم نشرها.", workflow_src)
        self.assertIn("scheduleModeForPlatforms", workflow_src)
        self.assertIn("طلب موافقة للنشر المجدول", workflow_src)
        self.assertIn("تأكيد اعتماد هذه المسودة للنشر المجدول الفعلي (LIVE)", workflow_src)
        self.assertIn("numberingSystem:'latn'", workflow_src)

        analytics_src = STUDIO_ANALYTICS_JS.read_text(encoding="utf-8")
        self.assertNotIn("toLocaleTimeString('en-GB'", analytics_src)
        self.assertIn("HTStudioDate?.formatTime", analytics_src)

    def test_runtime_health_uses_studio_date(self):
        src = RUNTIME_HEALTH_JS.read_text(encoding="utf-8")
        self.assertIn("window.HTStudioDate.format(value)", src)



    def test_preflight_uses_server_fingerprint_and_sanitize_draft_normalizes_scheduled_for(self):
        drafts_js = ROOT / "control_api" / "static" / "js" / "studio_drafts.js"
        payload_js = ROOT / "control_api" / "static" / "js" / "studio_payload.js"
        script = f"""
const fs = require('fs');
const vm = require('vm');

// 1. Verify sanitizeDraft normalizes scheduled_for (00Z -> 00.000Z, invalid -> null)
const store = new Map();
const draftsCtx = {{
  window: {{ crypto: {{ randomUUID: () => '00000000-0000-4000-8000-000000000099' }} }},
  crypto: {{ randomUUID: () => '00000000-0000-4000-8000-000000000099' }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, v),
  }},
  URL, Date, Math, Set, JSON, Error, Number,
}};
vm.runInNewContext(fs.readFileSync({json.dumps(str(drafts_js))}, 'utf8'), draftsCtx);
const D = draftsCtx.window.HTStudioDrafts;
D.setOwner('owner-1');
const basePayload = (scheduled_for) => ({{
  master_text: 'خبر تجريبي',
  target_platforms: ['facebook'],
  scheduled_for,
  media: {{
    media_type: 'none',
    asset_id: null,
    mime_type: null,
    size_mb: null,
    duration_sec: null,
    aspect_ratio: null,
    has_public_url: false,
    item_count: null,
  }},
  variants: {{
    facebook: {{ message: 'خبر تجريبي', post_type: 'text', link_url: null, first_comment: null }},
  }},
}});
const synced = D.markSynced({{
  id: 'draft-1',
  title: 'Test',
  asset_url: null,
  created_at: '2027-01-01T08:00:00Z',
  updated_at: '2027-01-01T08:00:00Z',
  payload_fingerprint: 'fp-abc',
  payload: basePayload('2027-01-01T09:50:00Z'),
}});
const invalidDateSynced = D.markSynced({{
  id: 'draft-2',
  title: 'Invalid Date',
  asset_url: null,
  created_at: '2027-01-01T08:00:00Z',
  updated_at: '2027-01-01T08:00:00Z',
  payload_fingerprint: 'fp-invalid',
  payload: basePayload('not-a-valid-date'),
}});

// 2. Verify preflight() in studio_composer.js compares server payload_fingerprint when both exist
const composerSrc = fs.readFileSync({json.dumps(str(STUDIO_COMPOSER_JS))}, 'utf8');
const pfStart = composerSrc.indexOf('async function preflight()');
const pfEnd = composerSrc.indexOf('function renderPreflight(', pfStart);
if (pfStart < 0 || pfEnd <= pfStart) throw new Error('preflight function not found');

const payloadCtx = {{ window: {{}}, JSON }};
vm.runInNewContext(fs.readFileSync({json.dumps(str(payload_js))}, 'utf8'), payloadCtx);

async function runPreflightCase({{ savedScheduledFor, currentScheduledFor, savedFp, serverFp }}) {{
  const notes = [];
  let recorded = 0;
  const resultHost = {{ textContent: '', appendChild: (n) => notes.push(n.textContent) }};
  const pfBtn = {{ disabled: false }};
  const ctx = {{
    ownerId: 'owner-1',
    requestEpoch: 1,
    currentId: 'draft-1',
    $: (id) => (id === 'studioPreflight' ? pfBtn : resultHost),
    build: () => ({{ asset_url: '', payload: basePayload(currentScheduledFor) }}),
    HTStudioPayload: payloadCtx.window.HTStudioPayload,
    HTStudioDrafts: {{
      list: () => [{{
        id: 'draft-1',
        asset_url: '',
        updated_at: '2027-01-01T08:00:00Z',
        payload_fingerprint: savedFp,
        payload: basePayload(savedScheduledFor),
      }}],
    }},
    currentAccessToken: async () => 'tok',
    fetch: async () => ({{
      ok: true,
      json: async () => ({{ overall_status: 'ready_for_dry_run', payload_fingerprint: serverFp }}),
    }}),
    apiFailureMessage: () => 'err',
    renderPreflight: () => {{}},
    updatePreflightAvailability: () => {{}},
    document: {{ createElement: () => ({{ className: '', textContent: '' }}) }},
    window: {{ HTStudioWorkflow: {{ recordPreflight: () => {{ recorded += 1; return true; }} }} }},
    JSON, TypeError, Error,
  }};
  vm.runInNewContext(composerSrc.slice(pfStart, pfEnd), ctx);
  const res = await ctx.preflight();
  return {{ ready: res.ready, recorded, notesCount: notes.length }};
}}

(async () => {{
  const matchFp = await runPreflightCase({{
    savedScheduledFor: '2027-01-01T09:50:00Z',
    currentScheduledFor: '2027-01-01T09:50:00.000Z',
    savedFp: 'fp-same',
    serverFp: 'fp-same',
  }});
  const mismatchFp = await runPreflightCase({{
    savedScheduledFor: '2027-01-01T09:50:00Z',
    currentScheduledFor: '2027-01-01T09:50:00.000Z',
    savedFp: 'fp-saved',
    serverFp: 'fp-different',
  }});
  const localFallbackMatch = await runPreflightCase({{
    savedScheduledFor: '2027-01-01T09:50:00.000Z',
    currentScheduledFor: '2027-01-01T09:50:00.000Z',
    savedFp: null,
    serverFp: 'fp-server',
  }});
  const localFallbackMismatch = await runPreflightCase({{
    savedScheduledFor: '2027-01-01T09:50:00Z',
    currentScheduledFor: '2027-01-01T09:50:00.000Z',
    savedFp: null,
    serverFp: 'fp-server',
  }});
  console.log(JSON.stringify({{
    syncedScheduledFor: synced.payload.scheduled_for,
    invalidDateScheduledFor: invalidDateSynced.payload.scheduled_for,
    matchFp,
    mismatchFp,
    localFallbackMatch,
    localFallbackMismatch,
  }}));
}})();
"""
        out = run_node(script)
        self.assertEqual(out["syncedScheduledFor"], "2027-01-01T09:50:00.000Z")
        self.assertIsNone(out["invalidDateScheduledFor"])
        self.assertEqual(out["matchFp"], {"ready": True, "recorded": 1, "notesCount": 0})
        self.assertEqual(out["mismatchFp"], {"ready": False, "recorded": 0, "notesCount": 1})
        self.assertEqual(out["localFallbackMatch"], {"ready": True, "recorded": 1, "notesCount": 0})
        self.assertEqual(out["localFallbackMismatch"], {"ready": False, "recorded": 0, "notesCount": 1})


if __name__ == "__main__":
    unittest.main()
