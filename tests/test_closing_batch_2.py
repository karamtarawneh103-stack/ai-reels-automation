import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_HTML = ROOT / "control_api" / "dashboard.html"
APP_CSS = ROOT / "control_api" / "static" / "css" / "app.css"
STUDIO_DATE_JS = ROOT / "control_api" / "static" / "js" / "studio_date.js"
DRAFTS_SCREEN_JS = ROOT / "control_api" / "static" / "js" / "drafts_screen.js"
STUDIO_WORKFLOW_JS = ROOT / "control_api" / "static" / "js" / "studio_workflow.js"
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

        self.assertIn('<script src="/static/js/studio_date.js?v=1"></script>', html)
        self.assertLess(
            html.index("studio_date.js?v=1"),
            html.index("studio_drafts.js?v=8"),
        )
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
        self.assertEqual(res["fmtPm"], "\u206630/12/2026\u2069 · \u20665:00 م\u2069")
        self.assertEqual(res["fmtAm"], "\u206602/01/2027\u2069 · \u20669:00 ص\u2069")
        self.assertEqual(res["fmtMidnight"], "\u206602/01/2027\u2069 · \u206612:00 ص\u2069")
        self.assertEqual(res["fmtDate"], "\u206630/12/2026\u2069")
        self.assertEqual(res["fmtTime"], "\u20665:00 م\u2069")
        self.assertEqual(res["fmtSlot"], "\u20665:00 م\u2069")
        self.assertEqual(res["fmtEmpty"], "—")
        self.assertEqual(res["fmtInvalid"], "—")
        self.assertEqual(res["toIso"], "2027-01-02T06:00:00.000Z")
        self.assertIsNone(res["toIsoInvalid"])
        self.assertEqual(res["toLocal"], "2027-01-02T09:00")
        self.assertEqual(res["toLocalInvalid"], "")

    def test_schedule_picker_slots_youtube_note_and_save_pipeline(self):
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
  dispatchEvent: () => true,
}};

const callLog = [];
let preflightReady = true;
let btnDisabledDuringSave = false;

const window = {{
  document,
  location: {{ hash: '#studio' }},
  HTStudioDrafts: {{ list: () => [] }},
  HTStudioWorkflow: {{
    remoteState: () => ({{
      schedules: [
        {{
          target_key: 'facebook_news_publish',
          enabled: true,
          execution_mode: 'live',
          schedule_slots: [{{ local_time: '09:00' }}, {{ local_time: '17:00' }}, {{ local_time: '21:00' }}],
        }},
        {{
          target_key: 'instagram_reels_publish',
          enabled: false,
          execution_mode: 'dry_run',
          schedule_slots: [{{ local_time: '15:00' }}],
        }},
      ],
    }}),
    async requestApproval(draftId) {{
      callLog.push(['requestApproval', draftId]);
      return {{ id: 'app-1', draft_id: draftId, status: 'pending' }};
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
  // 1. Sync picker at 2027-01-02 10:00 Amman (07:00Z): 09:00 must be disabled, 17:00 & 21:00 enabled
  const nowMs = Date.parse('2027-01-02T07:00:00.000Z');
  window.HTStudioDraftsScreen.syncSchedulePicker({{ nowMs }});
  const slotOptions = elements.studioScheduleTime.options.map((o) => ({{ value: o.value, label: o.textContent, disabled: o.disabled }}));
  const hiddenVal = elements.studioScheduleFor.value;
  const ytHiddenForFb = elements.studioScheduleYoutubeNote.hidden;

  // 2. Select YouTube too -> note becomes visible
  platformInputs[2].checked = true;
  window.HTStudioDraftsScreen.syncSchedulePicker({{ nowMs }});
  const ytVisibleWithFb = !elements.studioScheduleYoutubeNote.hidden;
  const ytNoteText = elements.studioScheduleYoutubeNote.textContent;
  platformInputs[2].checked = false;

  // 3. Full schedule pipeline (success) with future date
  elements.studioScheduleFor.value = '2028-01-02T09:00';
  const okSuccess = await window.HTStudioDraftsScreen.handleScheduleSave();
  const successText = elements.studioScheduleResult.textContent;
  const successClass = elements.studioScheduleResult.className;
  const btnReenabled = !elements.studioScheduleSaveBtn.disabled;

  // 4. Preflight failure shows inline reason
  preflightReady = false;
  const okFail = await window.HTStudioDraftsScreen.handleScheduleSave();
  const failText = elements.studioScheduleResult.textContent;
  const failClass = elements.studioScheduleResult.className;

  console.log(JSON.stringify({{
    slotOptions,
    hiddenVal,
    ytHiddenForFb,
    ytVisibleWithFb,
    ytNoteText,
    callLog,
    btnDisabledDuringSave,
    btnReenabled,
    okSuccess,
    successText,
    successClass,
    okFail,
    failText,
    failClass,
  }}));
}})();
"""
        res = run_node(script)
        self.assertEqual([o["value"] for o in res["slotOptions"]], ["09:00", "17:00", "21:00"])
        self.assertTrue(res["slotOptions"][0]["disabled"])
        self.assertFalse(res["slotOptions"][1]["disabled"])
        self.assertEqual(res["hiddenVal"], "2027-01-02T17:00")
        self.assertTrue(res["ytHiddenForFb"])
        self.assertTrue(res["ytVisibleWithFb"])
        self.assertIn("النشر الآن", res["ytNoteText"])
        self.assertTrue(res["btnDisabledDuringSave"])
        self.assertTrue(res["btnReenabled"])
        self.assertTrue(res["okSuccess"])
        self.assertEqual(
            res["callLog"][:3],
            [["saveDraft"], ["runPreflight"], ["requestApproval", "draft-42"]],
        )
        self.assertIn("تمت الجدولة: يُنشر على Facebook يوم", res["successText"])
        self.assertIn("02/01/2028", res["successText"])
        self.assertIn("9:00 ص", res["successText"])
        self.assertIn("is-ok", res["successClass"])
        self.assertFalse(res["okFail"])
        self.assertIn("النص فارغ", res["failText"])
        self.assertIn("is-error", res["failClass"])

    def test_workflow_approval_copy_reflects_live_vs_dry_run(self):
        src = STUDIO_WORKFLOW_JS.read_text(encoding="utf-8")
        self.assertNotIn("تأكيد اعتماد هذه المسودة للانتقال إلى محاكاة خلفية فقط؟ لن يتم نشرها.", src)
        self.assertIn("scheduleModeForPlatforms", src)
        self.assertIn("طلب موافقة للنشر المجدول", src)
        self.assertIn("تأكيد اعتماد هذه المسودة للنشر المجدول الفعلي (LIVE)", src)

    def test_runtime_health_uses_studio_date(self):
        src = RUNTIME_HEALTH_JS.read_text(encoding="utf-8")
        self.assertIn("window.HTStudioDate.format(value)", src)


if __name__ == "__main__":
    unittest.main()
