from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_CSS = ROOT / "control_api" / "static" / "css" / "app.css"
ORBITAL_CSS = ROOT / "control_api" / "static" / "css" / "auth_orbital.css"
THEME_V3_CSS = ROOT / "control_api" / "static" / "css" / "theme_v3.css"
DASHBOARD_HTML = ROOT / "control_api" / "dashboard.html"
WORKFLOW_JS = ROOT / "control_api" / "static" / "js" / "studio_workflow.js"
COMPOSER_JS = ROOT / "control_api" / "static" / "js" / "studio_composer.js"
DRAFTS_SCREEN_JS = ROOT / "control_api" / "static" / "js" / "drafts_screen.js"


class AuthMotionAndPolishTests(unittest.TestCase):
    def test_auth_frame_blur_removed_and_orb_blur_untouched(self) -> None:
        app_css = APP_CSS.read_text(encoding="utf-8")
        orbital_css = ORBITAL_CSS.read_text(encoding="utf-8")
        self.assertNotIn("backdrop-filter:blur(22px)", app_css)
        self.assertNotIn("-webkit-backdrop-filter:blur(22px)", app_css)
        self.assertIn("backdrop-filter:blur(10px)", orbital_css)

    def test_orb_images_resized_and_versioned_in_dashboard_html(self) -> None:
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        for platform in ("facebook", "instagram", "youtube"):
            expected = f'src="/static/assets/auth-orbit-{platform}.webp?v=2" alt="" width="384" height="216"'
            self.assertIn(expected, html)

    def test_reduced_motion_exemptions_only_on_approved_elements(self) -> None:
        app_css = APP_CSS.read_text(encoding="utf-8")
        orbital_css = ORBITAL_CSS.read_text(encoding="utf-8")
        theme_css = THEME_V3_CSS.read_text(encoding="utf-8")

        self.assertNotIn("prefers-reduced-motion", orbital_css)
        self.assertNotIn(".footer-section::before,.logo-char{animation:none!important}", app_css)
        for token in (
            ":not(.auth-orbital-wrap)",
            ":not(.auth-orb-1)",
            ":not(.auth-orb-2)",
            ":not(.auth-orb-3)",
            ":not(.auth-title-sheen)",
            ":not(.logo-char)",
            ":not(.footer-section)",
        ):
            self.assertIn(token, app_css)
            self.assertIn(token, theme_css)

    def test_ht_confirm_dialog_styled_in_theme_v3_with_tokens_only(self) -> None:
        theme_css = THEME_V3_CSS.read_text(encoding="utf-8")
        for selector in (
            ':root[data-ui="v3"] .ht-confirm-overlay',
            ':root[data-ui="v3"] .ht-confirm-panel',
            ':root[data-ui="v3"] .ht-confirm-title',
            ':root[data-ui="v3"] .ht-confirm-message',
            ':root[data-ui="v3"] .ht-confirm-cancel',
            ':root[data-ui="v3"] .ht-confirm-accept',
            ':root[data-ui="v3"] .ht-confirm-accept.is-danger',
        ):
            self.assertIn(selector, theme_css)

    def test_schedule_editor_three_select_time_picker_behavior(self) -> None:
        script = r"""
const fs = require('node:fs');
const vm = require('node:vm');

function makeElement(tag) {
  const listeners = new Map();
  const el = {
    tagName: String(tag || 'div').toUpperCase(),
    className: '',
    type: '',
    value: '',
    textContent: '',
    disabled: false,
    checked: false,
    hidden: false,
    dataset: {},
    attributes: {},
    children: [],
    parentNode: null,
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] ?? null; },
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    append(...nodes) { nodes.forEach((n) => this.appendChild(n)); },
    replaceChildren(...nodes) {
      this.children = [];
      nodes.forEach((n) => this.appendChild(n));
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type) {
      const ev = { target: this, currentTarget: this };
      (listeners.get(type) || []).forEach((fn) => fn(ev));
    },
    dispatchEvent(ev) {
      (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
    },
    matches(sel) {
      if (sel === '[data-schedule-slot]') return this.dataset.scheduleSlot !== undefined;
      if (sel === '[data-schedule-slot-hour]') return this.dataset.scheduleSlotHour !== undefined;
      if (sel === '[data-schedule-slot-minute]') return this.dataset.scheduleSlotMinute !== undefined;
      if (sel === '[data-schedule-slot-period]') return this.dataset.scheduleSlotPeriod !== undefined;
      if (sel === '[data-schedule-enabled]') return this.dataset.scheduleEnabled !== undefined;
      if (sel === '[data-schedule-mode]') return this.dataset.scheduleMode !== undefined;
      if (sel === '[data-approval-mode]') return this.dataset.approvalMode !== undefined;
      if (sel === '[data-remove-schedule-slot]') return this.dataset.removeScheduleSlot !== undefined;
      if (sel === '.automation-slot-add') return this.className.split(/\s+/).includes('automation-slot-add');
      if (sel === '.automation-schedule-save') return this.className.split(/\s+/).includes('automation-schedule-save');
      if (sel === '.automation-slot-row') return this.className.split(/\s+/).includes('automation-slot-row');
      if (sel === '.automation-schedule-editor') return this.className.split(/\s+/).includes('automation-schedule-editor');
      return false;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = (node) => {
        for (const ch of node.children || []) {
          if (ch.matches && ch.matches(sel)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    get options() { return this.children.filter((c) => c.tagName === 'OPTION'); },
  };
  return el;
}

const byId = {
  calendarGrid: makeElement('div'),
  calendarUpcoming: makeElement('div'),
  calendarMonthLabel: makeElement('div'),
  approvalQueue: makeElement('div'),
  workflowEventLog: makeElement('div'),
  workflowPendingCount: makeElement('span'),
  workflowApprovedCount: makeElement('span'),
  workflowDryRunCount: makeElement('span'),
  automationScheduleList: makeElement('div'),
  publishJobList: makeElement('div'),
};

const putCalls = [];
const sandbox = {
  console,
  Date,
  Math,
  Set,
  Map,
  Array,
  Object,
  Number,
  String,
  JSON,
  URL,
  CustomEvent: function CustomEvent(type, opts) { this.type = type; this.detail = opts?.detail; },
  Event: function Event(type) { this.type = type; },
  localStorage: {
    _data: Object.create(null),
    getItem(k) { return this._data[k] ?? null; },
    setItem(k, v) { this._data[k] = String(v); },
  },
  document: {
    getElementById(id) { return byId[id] || null; },
    createElement(tag) { return makeElement(tag); },
    dispatchEvent() {},
  },
  HTStudioDrafts: { list: () => [] },
  HTStudioPayload: { fingerprint: () => 'fp' },
  window: {
    htConfirm: async () => true,
    htNotify: () => {},
    HTStudioComposer: {
      requestApi: async (url, opts) => {
        if (opts && opts.method === 'PUT') {
          putCalls.push({ url, body: JSON.parse(opts.body) });
          return { ok: true };
        }
        return {
          approvals: [],
          events: [],
          publish_jobs: [],
          schedules: [
            {
              target_key: 'facebook_news_generate',
              enabled: true,
              execution_mode: 'dry_run',
              approval_mode: 'manual',
              timezone: 'Asia/Amman',
              schedule_slots: [
                { local_time: '00:00', weekdays: [0,1,2,3,4,5,6] },
                { local_time: '07:23', weekdays: [0,1,2,3,4,5,6] },
                { local_time: '12:00', weekdays: [0,1,2,3,4,5,6] },
                { local_time: '19:05', weekdays: [0,1,2,3,4,5,6] },
              ],
            },
          ],
        };
      },
    },
  },
};
sandbox.window.document = sandbox.document;
sandbox.window.localStorage = sandbox.localStorage;
sandbox.globalThis = sandbox;

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

(async () => {
  sandbox.window.HTStudioWorkflow.setUser('owner-1');
  await new Promise((r) => setTimeout(r, 20));

  const card = byId.automationScheduleList.querySelectorAll('.automation-schedule-editor')[0];
  const rows = card.querySelectorAll('.automation-slot-row');
  const rendered = rows.map((row) => ({
    hiddenType: row.querySelector('[data-schedule-slot]').type,
    hiddenVal: row.querySelector('[data-schedule-slot]').value,
    hour: row.querySelector('[data-schedule-slot-hour]').value,
    minute: row.querySelector('[data-schedule-slot-minute]').value,
    period: row.querySelector('[data-schedule-slot-period]').value,
    minuteOptions: row.querySelector('[data-schedule-slot-minute]').options.map((o) => o.value),
  }));

  // Click add slot -> 5th row starts empty ("اختر الوقت") and hidden value ""
  const addBtn = card.querySelector('.automation-slot-add');
  addBtn.dispatch('click');
  const rowsAfterAdd = card.querySelectorAll('.automation-slot-row');
  const emptyRow = rowsAfterAdd[rowsAfterAdd.length - 1];
  const emptyState = {
    placeholder: emptyRow.querySelector('[data-schedule-slot-hour]').options[0].textContent,
    hour: emptyRow.querySelector('[data-schedule-slot-hour]').value,
    hiddenVal: emptyRow.querySelector('[data-schedule-slot]').value,
  };

  // Save with empty 5th slot -> only the 4 filled slots should be sent
  const saveBtn = card.querySelector('.automation-schedule-save');
  saveBtn.dispatch('click');
  await new Promise((r) => setTimeout(r, 20));
  const savedSlotsWithEmpty = putCalls[0]?.body?.schedule_slots?.map((s) => s.local_time) || [];

  // Now pick hour=3 on a new empty row -> auto-defaults to 00 AM => 03:00, then switch to PM => 15:00
  const freshCard = byId.automationScheduleList.querySelectorAll('.automation-schedule-editor')[0];
  freshCard.querySelector('.automation-slot-add').dispatch('click');
  const newRow = freshCard.querySelectorAll('.automation-slot-row')[4];
  const hSel = newRow.querySelector('[data-schedule-slot-hour]');
  const mSel = newRow.querySelector('[data-schedule-slot-minute]');
  const pSel = newRow.querySelector('[data-schedule-slot-period]');
  const hidden = newRow.querySelector('[data-schedule-slot]');
  hSel.value = '3';
  hSel.dispatch('change');
  const afterHourPick = { hour: hSel.value, minute: mSel.value, period: pSel.value, hidden: hidden.value };
  pSel.value = 'PM';
  pSel.dispatch('change');
  const afterPmPick = { hidden: hidden.value };

  process.stdout.write(JSON.stringify({ rendered, emptyState, savedSlotsWithEmpty, afterHourPick, afterPmPick }));
})();
"""
        proc = subprocess.run(
            ["node", "-e", script, str(WORKFLOW_JS)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        rendered = data["rendered"]
        self.assertEqual(len(rendered), 4)
        self.assertEqual([(r["hiddenType"], r["hiddenVal"], r["hour"], r["minute"], r["period"]) for r in rendered], [
            ("hidden", "00:00", "12", "00", "AM"),
            ("hidden", "07:23", "7", "23", "AM"),
            ("hidden", "12:00", "12", "00", "PM"),
            ("hidden", "19:05", "7", "05", "PM"),
        ])
        self.assertIn("23", rendered[1]["minuteOptions"])
        self.assertEqual(data["emptyState"], {"placeholder": "اختر الوقت", "hour": "", "hiddenVal": ""})
        self.assertEqual(data["savedSlotsWithEmpty"], ["00:00", "07:23", "12:00", "19:05"])
        self.assertEqual(data["afterHourPick"], {"hour": "3", "minute": "00", "period": "AM", "hidden": "03:00"})
        self.assertEqual(data["afterPmPick"], {"hidden": "15:00"})

    def test_schedule_result_banner_clears_on_open_new_schedule_and_platform_change(self) -> None:
        script = r"""
const fs = require('node:fs');
const vm = require('node:vm');

function makeEl(id) {
  const listeners = new Map();
  return {
    id,
    value: '',
    textContent: '',
    className: '',
    hidden: false,
    disabled: false,
    checked: false,
    dataset: {},
    options: [],
    addEventListener(t, fn) {
      if (!listeners.has(t)) listeners.set(t, []);
      listeners.get(t).push(fn);
    },
    dispatch(t) {
      (listeners.get(t) || []).forEach((fn) => fn({ target: this, currentTarget: this }));
    },
    children: [],
    appendChild(c) { this.children.push(c); return c; },
    append(...cs) { cs.forEach((c) => this.children.push(c)); },
    replaceChildren(...cs) { this.children = [...cs]; },
    setAttribute() {},
    getAttribute() { return null; },
    classList: { toggle() {}, add() {}, remove() {} },
    focus() {},
  };
}

const byId = {};
const getEl = (id) => (byId[id] || (byId[id] = makeEl(id)));
const fbPlatform = makeEl('platFb');
fbPlatform.value = 'facebook';
fbPlatform.checked = true;
const igPlatform = makeEl('platIg');
igPlatform.value = 'instagram';
const platformNodes = [fbPlatform, igPlatform];

const docListeners = new Map();
const sandbox = {
  console,
  Date,
  Math,
  Set,
  Map,
  Array,
  Object,
  Number,
  String,
  JSON,
  URL,
  CustomEvent: function CustomEvent(type, opts) { this.type = type; this.detail = opts?.detail; },
  document: {
    readyState: 'complete',
    getElementById: (id) => getEl(id),
    createElement: (tag) => makeEl(tag),
    querySelector: () => null,
    querySelectorAll: (sel) => {
      if (sel === 'input[name="studioPlatform"]') return platformNodes;
      if (sel === 'input[name="studioPlatform"]:checked') return platformNodes.filter((n) => n.checked);
      return [];
    },
    addEventListener(t, fn) {
      if (!docListeners.has(t)) docListeners.set(t, []);
      docListeners.get(t).push(fn);
    },
    dispatchEvent(ev) {
      (docListeners.get(ev.type) || []).forEach((fn) => fn(ev));
    },
  },
  HTStudioDrafts: {
    list: () => [{ id: 'd1', title: 'Draft 1', payload: { target_platforms: ['facebook'], variants: {} } }],
    setOwner() {},
  },
  HTStudioPreviews: { render: () => '' },
  HTStudioPayload: { fingerprint: () => 'fp' },
  window: {
    location: { hash: '#studio' },
    htConfirm: async () => true,
    htNotify: () => {},
  },
};
sandbox.window.document = sandbox.document;
sandbox.globalThis = sandbox;

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
sandbox.window.HTStudioComposer.init();

const resultBox = getEl('studioScheduleResult');
function seedBanner() {
  resultBox.textContent = 'تمت الجدولة سابقاً';
  resultBox.className = 'studio-schedule-result is-ok';
  resultBox.hidden = false;
}

// 1. Opening a draft via composer.openDraft (loadDraft -> reset)
seedBanner();
sandbox.window.HTStudioComposer.openDraft('d1');
const afterOpenDraft = { text: resultBox.textContent, hidden: resultBox.hidden };

// 2. Starting a new draft via #studioNewDraft click
seedBanner();
getEl('studioNewDraft').dispatch('click');

(async () => {
  await new Promise((r) => setTimeout(r, 10));
  const afterNewDraft = { text: resultBox.textContent, hidden: resultBox.hidden };

  // 3. Changing scheduled time
  seedBanner();
  getEl('studioScheduleTime').dispatch('change');
  const afterTimeChange = { text: resultBox.textContent, hidden: resultBox.hidden };

  // 4. Changing target platform
  seedBanner();
  igPlatform.checked = true;
  igPlatform.dispatch('change');
  const afterPlatformChange = { text: resultBox.textContent, hidden: resultBox.hidden };

  process.stdout.write(JSON.stringify({ afterOpenDraft, afterNewDraft, afterTimeChange, afterPlatformChange }));
})();
"""
        proc = subprocess.run(
            ["node", "-e", script, str(COMPOSER_JS), str(DRAFTS_SCREEN_JS)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        for key in ("afterOpenDraft", "afterNewDraft", "afterTimeChange", "afterPlatformChange"):
            self.assertEqual(data[key], {"text": "", "hidden": True}, f"Failed for {key}: {data[key]}")


if __name__ == "__main__":
    unittest.main()
