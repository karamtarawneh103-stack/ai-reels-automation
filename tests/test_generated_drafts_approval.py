from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from control_api.studio_approval_service import (
    StudioApprovalRequestError,
    can_auto_approve_approval,
    request_draft_approval,
)
from control_api.studio_models import StudioPostPayload
from control_api.studio_repository import InMemoryStudioRepository
from tests.test_facebook_news_generator import (
    URL_1,
    URL_2,
    FakeGemini,
    FakeSource,
    article,
)
from tests.test_instagram_reels_generator import (
    FakeRenderer,
    FakeVoiceGenerator,
    FakeWikimediaClient,
)
from workers.generators.facebook_news_generator import FacebookNewsGenerator
from workers.generators.instagram_reels_generator import InstagramReelsGenerator


ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_JS = ROOT / "control_api" / "static" / "js" / "studio_workflow.js"

OWNER = "00000000-0000-4000-8000-000000000001"
AMMAN = ZoneInfo("Asia/Amman")
# 07:00 Asia/Amman == 04:00:00Z (real server format without fractional seconds).
NOW = datetime(2026, 12, 19, 4, 0, 0, tzinfo=timezone.utc)
NOW_SERVER_ISO = "2026-12-19T04:00:00Z"
FACEBOOK_PAGE_ID = "1626432154290530"
INSTAGRAM_ACCOUNT_ID = "17841403590067206"


def _meta_connections(platforms: tuple[str, ...]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    if "facebook" in platforms:
        rows.append({
            "platform": "facebook",
            "external_account_id": FACEBOOK_PAGE_ID,
            "account_name": "Approved Facebook Page",
            "connection_status": "connected",
            "granted_scopes": ["pages_manage_posts", "pages_manage_engagement"],
            "token_expires_at": None,
        })
    if "instagram" in platforms:
        rows.append({
            "platform": "instagram",
            "external_account_id": INSTAGRAM_ACCOUNT_ID,
            "account_name": "Approved Instagram Account",
            "connection_status": "connected",
            "granted_scopes": ["instagram_basic", "instagram_content_publish"],
            "token_expires_at": None,
        })
    return rows


def _save_publish_schedule(
    repo: InMemoryStudioRepository,
    target_key: str,
    times: list[str],
    *,
    execution_mode: str = "dry_run",
    approval_mode: str = "manual",
) -> dict[str, object]:
    return repo.save_schedule({
        "p_owner_user_id": OWNER,
        "p_target_key": target_key,
        "p_enabled": True,
        "p_execution_mode": execution_mode,
        "p_approval_mode": approval_mode,
        "p_require_approval": True,
        "p_timezone": "Asia/Amman",
        "p_schedule_slots": [
            {"local_time": value, "weekdays": list(range(7))}
            for value in times
        ],
    })


class GeneratedDraftsApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._owner_env = patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER})
        self._owner_env.start()
        self.addCleanup(self._owner_env.stop)

    def _facebook_generator(self, repo: InMemoryStudioRepository) -> FacebookNewsGenerator:
        return FacebookNewsGenerator(
            repository=repo,
            gemini_client=FakeGemini(),
            source_fetcher=FakeSource([
                article("الخبر الأول", URL_1),
                article("الخبر الثاني", URL_2),
            ]),
        )

    def _instagram_generator(
        self,
        repo: InMemoryStudioRepository,
    ) -> InstagramReelsGenerator:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return InstagramReelsGenerator(
            repository=repo,
            wikimedia_client=FakeWikimediaClient(),
            voice_generator=FakeVoiceGenerator(),
            renderer=FakeRenderer(),
            workdir_root=temp.name,
        )

    def test_facebook_generator_manual_mode_leaves_approvals_pending(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW
        schedule = _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30", "13:45"],
            execution_mode="dry_run",
            approval_mode="manual",
        )
        repo.list_meta_credentials = lambda owner, platforms: _meta_connections(("facebook",))
        generator = self._facebook_generator(repo)
        job = {
            "id": "job-fb-manual",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW_SERVER_ISO,
            "_schedule_rows": [schedule],
        }

        result = generator.handle(OWNER, job)

        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(result["approval_errors"], [])
        self.assertNotIn("error_code", result)
        self.assertEqual(len(result["approvals"]), 2)
        self.assertTrue(all(item["status"] == "pending" for item in result["approvals"]))
        drafts = repo.list_drafts(OWNER)
        self.assertEqual(len(drafts), 2)
        self.assertTrue(all(draft.get("asset_url") is None for draft in drafts))
        amman_slots = sorted(
            datetime.fromisoformat(draft["payload"]["scheduled_for"]).astimezone(AMMAN).strftime("%Y-%m-%d %H:%M")
            for draft in drafts
        )
        self.assertEqual(amman_slots, ["2026-12-19 10:30", "2026-12-19 13:45"])
        approvals = repo.list_approvals(OWNER)
        self.assertEqual(len(approvals), 2)
        self.assertTrue(all(row["status"] == "pending" for row in approvals))

    def test_facebook_generator_auto_mode_auto_approves_drafts(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW
        schedule = _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30", "13:45"],
            execution_mode="live",
            approval_mode="auto",
        )
        repo.list_meta_credentials = lambda owner, platforms: _meta_connections(("facebook",))
        generator = self._facebook_generator(repo)
        job = {
            "id": "job-fb-auto",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW_SERVER_ISO,
            "_schedule_rows": [schedule],
        }

        result = generator.handle(OWNER, job)

        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(result["approval_errors"], [])
        self.assertNotIn("error_code", result)
        self.assertEqual(len(result["approvals"]), 2)
        self.assertTrue(all(item["status"] == "approved" for item in result["approvals"]))
        approvals = repo.list_approvals(OWNER)
        self.assertEqual(len(approvals), 2)
        self.assertTrue(all(row["status"] == "approved" for row in approvals))

    def test_instagram_generator_manual_and_auto_modes_with_uploaded_media(self) -> None:
        for approval_mode, expected_status in (("manual", "pending"), ("auto", "approved")):
            with self.subTest(approval_mode=approval_mode):
                repo = InMemoryStudioRepository()
                repo._now = lambda: NOW
                schedule = _save_publish_schedule(
                    repo,
                    "instagram_reels_publish",
                    ["10:30", "13:45", "17:20"],
                    execution_mode="live",
                    approval_mode=approval_mode,
                )
                repo.list_meta_credentials = lambda owner, platforms: _meta_connections(("instagram",))
                generator = self._instagram_generator(repo)
                job = {
                    "id": f"job-ig-{approval_mode}",
                    "owner_user_id": OWNER,
                    "target_key": "instagram_reels_generate",
                    "attempts": 1,
                    "scheduled_for": NOW_SERVER_ISO,
                    "_schedule_rows": [schedule],
                }

                result = generator.handle(OWNER, job)

                self.assertEqual(result["status"], "dry_run_completed")
                self.assertEqual(result["generated_count"], 3)
                self.assertEqual(result["approval_errors"], [])
                self.assertNotIn("error_code", result)
                self.assertEqual(len(result["approvals"]), 3)
                self.assertTrue(all(item["status"] == expected_status for item in result["approvals"]))
                drafts = repo.list_drafts(OWNER)
                self.assertEqual(len(drafts), 3)
                for draft in drafts:
                    self.assertIsNone(draft.get("asset_url"))
                    media = draft["payload"]["media"]
                    self.assertEqual(media["media_type"], "video")
                    self.assertEqual(media["mime_type"], "video/mp4")
                    self.assertTrue(media.get("asset_id"))
                    self.assertAlmostEqual(media["aspect_ratio"], 9 / 16, places=4)
                amman_slots = sorted(
                    datetime.fromisoformat(draft["payload"]["scheduled_for"]).astimezone(AMMAN).strftime("%Y-%m-%d %H:%M")
                    for draft in drafts
                )
                self.assertEqual(
                    amman_slots,
                    ["2026-12-19 10:30", "2026-12-19 13:45", "2026-12-19 17:20"],
                )
                approvals = repo.list_approvals(OWNER)
                self.assertEqual(len(approvals), 3)
                self.assertTrue(all(row["status"] == expected_status for row in approvals))

    def test_approval_failure_keeps_drafts_saved_and_records_error_code(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW
        schedule = _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30", "13:45"],
            execution_mode="dry_run",
            approval_mode="auto",
        )
        # Disconnected account causes preflight to block approval creation.
        repo.list_meta_credentials = lambda owner, platforms: []
        generator = self._facebook_generator(repo)
        job = {
            "id": "job-fb-preflight-fail",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW_SERVER_ISO,
            "_schedule_rows": [schedule],
        }

        result = generator.handle(OWNER, job)

        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(len(repo.list_drafts(OWNER)), 2)
        self.assertEqual(repo.list_approvals(OWNER), [])
        self.assertEqual(result["approvals"], [])
        self.assertEqual(len(result["approval_errors"]), 2)
        self.assertEqual(result["error_code"], "approval_preflight_blocked")

    def test_repository_create_approval_exception_keeps_drafts_saved_and_records_error(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW
        schedule = _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30", "13:45"],
            execution_mode="dry_run",
            approval_mode="manual",
        )
        repo.list_meta_credentials = lambda owner, platforms: _meta_connections(("facebook",))
        repo.create_approval = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("db_down"))
        generator = self._facebook_generator(repo)
        job = {
            "id": "job-fb-create-fail",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW_SERVER_ISO,
            "_schedule_rows": [schedule],
        }

        result = generator.handle(OWNER, job)

        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(len(repo.list_drafts(OWNER)), 2)
        self.assertEqual(result["approvals"], [])
        self.assertEqual(len(result["approval_errors"]), 2)
        self.assertEqual(result["error_code"], "approval_request_failed")

    def test_can_auto_approve_conditions_match_policy(self) -> None:
        valid_fb = {
            "owner_user_id": OWNER,
            "target_key": "facebook_news_publish",
            "enabled": True,
            "execution_mode": "live",
            "approval_mode": "auto",
            "require_approval": True,
        }
        valid_ig = {
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_publish",
            "enabled": True,
            "execution_mode": "live",
            "approval_mode": "auto",
            "require_approval": True,
        }
        self.assertTrue(can_auto_approve_approval(OWNER, ["facebook"], [valid_fb]))
        self.assertTrue(can_auto_approve_approval(OWNER, ["facebook", "instagram"], [valid_fb, valid_ig]))
        self.assertFalse(can_auto_approve_approval(OWNER, ["facebook"], [{**valid_fb, "approval_mode": "manual"}]))
        self.assertFalse(can_auto_approve_approval(OWNER, ["facebook"], [{**valid_fb, "enabled": False}]))
        self.assertFalse(can_auto_approve_approval(OWNER, ["facebook"], [{**valid_fb, "require_approval": False}]))
        self.assertFalse(can_auto_approve_approval(OWNER, ["youtube"], [valid_fb]))
        self.assertFalse(
            can_auto_approve_approval(
                OWNER,
                ["facebook", "instagram"],
                [valid_fb, {**valid_ig, "execution_mode": "dry_run"}],
            )
        )

    def test_shared_request_draft_approval_accepts_server_00z_shape_and_null_asset_url(self) -> None:
        repo = InMemoryStudioRepository()
        repo._now = lambda: NOW
        _save_publish_schedule(
            repo,
            "facebook_news_publish",
            ["10:30"],
            execution_mode="live",
            approval_mode="auto",
        )
        payload = StudioPostPayload.model_validate({
            "master_text": "منشور تجريبي مطابق لشكل الخادم الحقيقي.",
            "target_platforms": ["facebook"],
            "scheduled_for": "2026-12-19T07:30:00Z",
            "media": {"media_type": "none", "has_public_url": False},
            "variants": {
                "facebook": {
                    "message": "منشور تجريبي مطابق لشكل الخادم الحقيقي.",
                    "post_type": "text",
                }
            },
        })
        saved = repo.save_draft(
            OWNER,
            {
                "id": "draft-real-shape-1",
                "title": "منشور تجريبي",
                "payload": payload.model_dump(mode="json"),
                "asset_url": None,
            },
        )
        outcome = request_draft_approval(
            repo,
            OWNER,
            str(saved["id"]),
            payload,
            _meta_connections(("facebook",)),
            asset_url=None,
        )
        self.assertEqual(outcome["approval"]["status"], "approved")
        self.assertEqual(outcome["approval"]["payload_fingerprint"], saved["payload_fingerprint"])

    def test_shared_request_draft_approval_rejects_unscheduled_payload(self) -> None:
        repo = InMemoryStudioRepository()
        payload = StudioPostPayload.model_validate({
            "master_text": "نص تجريبي",
            "target_platforms": ["facebook"],
            "scheduled_for": None,
            "media": {"media_type": "none", "has_public_url": False},
            "variants": {"facebook": {"message": "نص تجريبي", "post_type": "text"}},
        })
        with self.assertRaises(StudioApprovalRequestError) as caught:
            request_draft_approval(
                repo,
                OWNER,
                "draft-no-schedule",
                payload,
                _meta_connections(("facebook",)),
            )
        self.assertEqual(caught.exception.error_code, "approval_schedule_missing")


class ScheduleApprovalCheckboxUITests(unittest.TestCase):
    def test_schedule_editor_checkbox_hint_hiding_and_live_auto_confirm(self) -> None:
        script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function makeEl(tag) {{
  const listeners = new Map();
  const el = {{
    tagName: String(tag).toUpperCase(),
    className: '',
    textContent: '',
    value: '',
    type: '',
    checked: false,
    disabled: false,
    required: false,
    dataset: {{}},
    attrs: {{}},
    children: [],
    parentNode: null,
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] ?? null; }},
    append(...nodes) {{
      for (const n of nodes) {{
        if (!n) continue;
        n.parentNode = this;
        this.children.push(n);
      }}
    }},
    appendChild(n) {{ this.append(n); return n; }},
    replaceChildren(...nodes) {{
      this.children = [];
      this.append(...nodes);
    }},
    addEventListener(evt, fn) {{
      if (!listeners.has(evt)) listeners.set(evt, []);
      listeners.get(evt).push(fn);
    }},
    dispatchEvent(evt) {{
      const name = typeof evt === 'string' ? evt : evt.type;
      for (const fn of (listeners.get(name) || [])) fn({{ target: this, currentTarget: this }});
      return true;
    }},
    matches(sel) {{
      if (sel === '[data-schedule-enabled]') return this.dataset.scheduleEnabled === 'true';
      if (sel === '[data-schedule-mode]') return this.dataset.scheduleMode === 'true';
      if (sel === '[data-approval-mode]') return this.dataset.approvalMode === 'true';
      if (sel === '[data-schedule-slot]') return this.dataset.scheduleSlot === 'true';
      if (sel === '.automation-approval-hint') return this.className.split(/\\s+/).includes('automation-approval-hint');
      if (sel === '.automation-schedule-save') return this.className.split(/\\s+/).includes('automation-schedule-save');
      if (sel === '.automation-schedule-editor') return this.className.split(/\\s+/).includes('automation-schedule-editor');
      return false;
    }},
    querySelectorAll(sel) {{
      const out = [];
      const walk = (node) => {{
        for (const child of (node.children || [])) {{
          if (child.matches && child.matches(sel)) out.push(child);
          walk(child);
        }}
      }};
      walk(this);
      return out;
    }},
    querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }},
  }};
  return el;
}}

function textOf(node) {{
  let out = node.textContent || '';
  for (const child of (node.children || [])) out += ' ' + textOf(child);
  return out;
}}

const elements = {{
  calendarGrid: makeEl('div'),
  calendarUpcoming: makeEl('div'),
  calendarMonthLabel: makeEl('h3'),
  approvalQueue: makeEl('div'),
  workflowEventLog: makeEl('div'),
  workflowPendingCount: makeEl('strong'),
  workflowApprovedCount: makeEl('strong'),
  workflowDryRunCount: makeEl('strong'),
  workflowStorageNotice: makeEl('p'),
  automationScheduleList: makeEl('div'),
  publishJobList: makeEl('div'),
}};

let remoteSchedules = [
  {{
    target_key: 'facebook_news_generate',
    enabled: true,
    execution_mode: 'dry_run',
    approval_mode: 'manual',
    require_approval: true,
    timezone: 'Asia/Amman',
    schedule_slots: [{{ local_time: '07:00', weekdays: [0,1,2,3,4,5,6] }}],
  }},
  {{
    target_key: 'facebook_news_publish',
    enabled: true,
    execution_mode: 'live',
    approval_mode: 'manual',
    require_approval: true,
    timezone: 'Asia/Amman',
    schedule_slots: [{{ local_time: '09:00', weekdays: [0,1,2,3,4,5,6] }}],
  }},
  {{
    target_key: 'instagram_reels_generate',
    enabled: false,
    execution_mode: 'dry_run',
    approval_mode: 'manual',
    require_approval: true,
    timezone: 'Asia/Amman',
    schedule_slots: [{{ local_time: '07:00', weekdays: [0,1,2,3,4,5,6] }}],
  }},
  {{
    target_key: 'instagram_reels_publish',
    enabled: true,
    execution_mode: 'dry_run',
    approval_mode: 'auto',
    require_approval: true,
    timezone: 'Asia/Amman',
    schedule_slots: [{{ local_time: '15:00', weekdays: [0,1,2,3,4,5,6] }}],
  }},
];

const putCalls = [];
const confirmCalls = [];
let nextConfirmAnswer = false;
const store = new Map();

const sandbox = {{
  document: {{
    getElementById: (id) => elements[id] || null,
    createElement: (tag) => makeEl(tag),
    dispatchEvent: () => true,
  }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
  }},
  CustomEvent: function CustomEvent(type, init) {{ this.type = type; this.detail = init?.detail; }},
  Event: function Event(type) {{ this.type = type; }},
  HTStudioDrafts: {{ list: () => [] }},
  HTStudioPayload: {{ fingerprint: () => 'fp' }},
  URL,
  Date,
  Map,
  Set,
  JSON,
  String,
  Number,
  Array,
  Object,
  encodeURIComponent,
  window: {{}},
}};
sandbox.window = sandbox;
sandbox.htNotify = () => {{}};
sandbox.htConfirm = async (msg, opts) => {{
  confirmCalls.push({{ msg, opts }});
  return nextConfirmAnswer;
}};
sandbox.HTStudioComposer = {{
  requestApi: async (path, options) => {{
    if (path === '/api/v1/studio/workflow-state') {{
      return {{ schedules: remoteSchedules, publish_jobs: [], approvals: [], events: [] }};
    }}
    if (path.startsWith('/api/v1/studio/automation-schedules/') && options?.method === 'PUT') {{
      const body = JSON.parse(options.body);
      putCalls.push({{ path, body }});
      const targetKey = decodeURIComponent(path.split('/').pop());
      remoteSchedules = remoteSchedules.map(row => row.target_key === targetKey ? {{ ...row, ...body }} : row);
      return {{ ok: true }};
    }}
    throw new Error('Unexpected API call: ' + path);
  }},
}};

vm.runInNewContext(fs.readFileSync({json.dumps(str(WORKFLOW_JS))}, 'utf8'), sandbox);

(async () => {{
  sandbox.HTStudioWorkflow.setUser('owner-1');
  await new Promise(r => setTimeout(r, 20));

  const cards = elements.automationScheduleList.querySelectorAll('.automation-schedule-editor');
  assert.equal(cards.length, 4);
  const [fbGen, fbPub, igGen, igPub] = cards;

  // Generator cards hide the approval checkbox, omit approval from status line, and keep sending manual.
  assert.equal(fbGen.querySelector('[data-approval-mode]'), null);
  assert.equal(igGen.querySelector('[data-approval-mode]'), null);
  for (const genCard of [fbGen, igGen]) {{
    const genText = textOf(genCard);
    assert.ok(genText.includes('المنطقة الزمنية: Asia/Amman · التنفيذ: DRY_RUN'));
    assert.ok(!genText.includes('الموافقة:'));
    assert.ok(!genText.includes('اشتراط موافقة المالك'));
  }}
  fbGen.querySelector('.automation-schedule-save').dispatchEvent('click');
  await new Promise(r => setTimeout(r, 20));
  assert.equal(putCalls.length, 1);
  assert.equal(putCalls[0].body.approval_mode, 'manual');

  // Re-fetch cards after re-render.
  const cards2 = elements.automationScheduleList.querySelectorAll('.automation-schedule-editor');
  const [, fbPub2, , igPub2] = cards2;

  // Publish cards have checkbox + dynamic hint + updated status text.
  const fbCheckbox = fbPub2.querySelector('[data-approval-mode]');
  assert.equal(fbCheckbox.type, 'checkbox');
  assert.equal(fbCheckbox.checked, true);
  assert.ok(textOf(fbPub2).includes('اطلب موافقتي قبل النشر'));
  assert.equal(fbPub2.querySelector('.automation-approval-hint').textContent, 'كل منشور ينتظر في «الموافقات» حتى تعتمده.');
  assert.ok(textOf(fbPub2).includes('المنطقة الزمنية: Asia/Amman · الموافقة: مطلوبة قبل النشر · التنفيذ: LIVE'));
  assert.ok(!textOf(fbPub2).includes('اشتراط موافقة المالك'));

  const igCheckbox = igPub2.querySelector('[data-approval-mode]');
  assert.equal(igCheckbox.type, 'checkbox');
  assert.equal(igCheckbox.checked, false);
  assert.equal(igPub2.querySelector('.automation-approval-hint').textContent, 'يُنشر كل منشور في موعده من تلقاء المنصة.');
  assert.ok(textOf(igPub2).includes('المنطقة الزمنية: Asia/Amman · الموافقة: غير مطلوبة (نشر تلقائي) · التنفيذ: DRY_RUN'));
  assert.ok(!textOf(igPub2).includes('اشتراط موافقة المالك'));

  // Unchecking LIVE publish card + Cancel reverts checkbox and sends no PUT.
  fbCheckbox.checked = false;
  fbCheckbox.dispatchEvent('change');
  assert.equal(fbPub2.querySelector('.automation-approval-hint').textContent, 'يُنشر كل منشور في موعده من تلقاء المنصة.');
  nextConfirmAnswer = false;
  fbPub2.querySelector('.automation-schedule-save').dispatchEvent('click');
  await new Promise(r => setTimeout(r, 20));
  assert.equal(confirmCalls.length, 1);
  assert.equal(
    confirmCalls[0].msg,
    'بإزالة الإشارة سيُنشر كل منشور مجدول أو مولَّد على هذه المنصة في موعده بلا مراجعة منك.'
  );
  assert.equal(confirmCalls[0].opts.confirmText, 'نشر تلقائي');
  assert.equal(confirmCalls[0].opts.cancelText, 'إبقاء الموافقة');
  assert.equal(fbCheckbox.checked, true);
  assert.equal(fbPub2.querySelector('.automation-approval-hint').textContent, 'كل منشور ينتظر في «الموافقات» حتى تعتمده.');
  assert.equal(putCalls.length, 1);

  // Unchecking LIVE publish card + Confirm sends PUT with approval_mode: auto.
  fbCheckbox.checked = false;
  fbCheckbox.dispatchEvent('change');
  nextConfirmAnswer = true;
  fbPub2.querySelector('.automation-schedule-save').dispatchEvent('click');
  await new Promise(r => setTimeout(r, 20));
  assert.equal(confirmCalls.length, 2);
  assert.equal(putCalls.length, 2);
  assert.equal(putCalls[1].path, '/api/v1/studio/automation-schedules/facebook_news_publish');
  assert.equal(putCalls[1].body.approval_mode, 'auto');

  const cards3 = elements.automationScheduleList.querySelectorAll('.automation-schedule-editor');
  assert.ok(textOf(cards3[1]).includes('المنطقة الزمنية: Asia/Amman · الموافقة: غير مطلوبة (نشر تلقائي) · التنفيذ: LIVE'));
  assert.ok(!textOf(cards3[1]).includes('اشتراط موافقة المالك'));

  // Saving DRY_RUN publish card with checkbox unchecked does NOT prompt LIVE auto-publish confirm.
  const igCard3 = cards3[3];
  igCard3.dataset.currentApprovalMode = 'manual';
  igCard3.querySelector('.automation-schedule-save').dispatchEvent('click');
  await new Promise(r => setTimeout(r, 20));
  assert.equal(confirmCalls.length, 2);
  assert.equal(putCalls.length, 3);
  assert.equal(putCalls[2].body.approval_mode, 'auto');

  console.log('APPROVAL_CHECKBOX_UI_OK');
}})().catch(err => {{ console.error(err); process.exit(1); }});
"""
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("APPROVAL_CHECKBOX_UI_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
