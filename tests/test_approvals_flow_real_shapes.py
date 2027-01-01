"""Approvals flow against the shapes the real server returns.

create_studio_approval answers {id, status, idempotent_replay} only, and the drafts list and the
workflow state arrive in no fixed order, so the page must not depend on extra fields or on timing.
"""
import json
import subprocess
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "control_api" / "static" / "js"

DRAFTS_HARNESS = textwrap.dedent("""
    const fs = require('node:fs');
    const vm = require('node:vm');
    const store = new Map();
    const context = {
      window: {}, console,
      localStorage: { getItem: k => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k) },
      crypto: { randomUUID: () => 'local-' + Math.random().toString(16).slice(2) },
      Date, JSON, Map, Set, Array, Object, String, Number, Error, URL,
    };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
    const drafts = context.window.HTStudioDrafts;
    drafts.setOwner('owner-1');
    const payload = { master_text: 'نص', target_platforms: ['facebook'], scheduled_for: null, media: { media_type: 'none', asset_id: null, has_public_url: false }, variants: { facebook: { message: 'نص', post_type: 'text', link_url: null, first_comment: null } } };
    const remote = id => ({ id, title: id, payload, asset_url: null, created_at: '2027-01-01T04:00:00+00:00', updated_at: '2027-01-01T04:00:00+00:00', payload_fingerprint: 'a'.repeat(64) });
    const ids = () => drafts.list().map(row => row.id + ':' + row.persistence_mode).sort();
    const out = {};
    // Three synced drafts and one that exists only on this device.
    drafts.mergeRemote([remote('kept'), remote('archived-elsewhere'), remote('also-archived')]);
    drafts.save({ id: 'local-only', title: 'محلية', payload, asset_url: null });
    out.before = ids();
    // An incomplete list (or a call without options) never removes anything.
    drafts.mergeRemote([remote('kept')]);
    out.afterPlainMerge = ids();
    drafts.mergeRemote([remote('kept')], { complete: false, startedAt: Date.now() + 1000 });
    out.afterIncomplete = ids();
    // A list requested before a draft was saved or confirmed here is stale for that draft and removes nothing.
    const requestedAt = Date.now() - 5000;
    drafts.markSynced(remote('saved-during-request'));
    drafts.mergeRemote([remote('kept')], { complete: true, startedAt: requestedAt });
    out.afterStaleList = ids();
    // The next complete list, requested later, is the truth for synced drafts; local-only ones stay.
    drafts.mergeRemote([remote('kept'), remote('saved-during-request')], { complete: true, startedAt: Date.now() + 1000 });
    out.afterComplete = ids();
    drafts.mergeRemote([], { complete: true, startedAt: Date.now() + 1000 });
    out.afterEmptyComplete = ids();
    process.stdout.write(JSON.stringify(out));
""")


class GhostDraftTests(unittest.TestCase):
    def test_complete_server_list_removes_synced_drafts_archived_elsewhere(self) -> None:
        done = subprocess.run(
            ["node", "-e", DRAFTS_HARNESS, str(JS / "studio_drafts.js")],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr[-800:])
        out = json.loads(done.stdout)
        everything = ["also-archived:supabase", "archived-elsewhere:supabase", "kept:supabase", "local-only:local"]
        self.assertEqual(out["before"], everything)
        self.assertEqual(out["afterPlainMerge"], everything)
        self.assertEqual(out["afterIncomplete"], everything)
        self.assertEqual(out["afterStaleList"], sorted(everything + ["saved-during-request:supabase"]))
        self.assertEqual(out["afterComplete"], ["kept:supabase", "local-only:local", "saved-during-request:supabase"])
        self.assertEqual(out["afterEmptyComplete"], ["local-only:local"])

    def test_composer_marks_the_list_complete_only_below_the_server_limit(self) -> None:
        composer = (JS / "studio_composer.js").read_text(encoding="utf-8")
        self.assertIn("const SERVER_DRAFT_LIST_LIMIT=500;", composer)
        self.assertIn("complete:Array.isArray(result.items)&&items.length<SERVER_DRAFT_LIST_LIMIT,startedAt", composer)
        self.assertIn("refreshServerDrafts:loadServerDrafts", composer)
        repository = (ROOT / "control_api" / "studio_repository.py").read_text(encoding="utf-8")
        start = repository.index('self._client.table("studio_drafts")', repository.index("class SupabaseStudioRepository"))
        self.assertIn(".limit(500)", repository[start:start + 400])


class ApprovalRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = (JS / "studio_workflow.js").read_text(encoding="utf-8")

    def test_new_request_uses_the_saved_draft_fingerprint_when_the_server_omits_it(self) -> None:
        # Without the fallback the card read «المسودة تغيرت · طلب قديم» and offered no buttons.
        self.assertIn("draft_payload_fingerprint:approval.payload_fingerprint||serverFingerprint,", self.workflow)
        self.assertIn("write(latest);render();void loadRemoteWorkflow();return record", self.workflow)

    def test_drafts_are_read_before_the_workflow_state(self) -> None:
        start = self.workflow.index("async function loadRemoteWorkflow(){")
        body = self.workflow[start:start + 900]
        self.assertLess(body.index("refreshServerDrafts"), body.index("/api/v1/studio/workflow-state"))

    def test_state_is_read_again_on_screen_change_and_tab_return(self) -> None:
        self.assertIn("const REMOTE_REFRESH_MIN_MS=30000;", self.workflow)
        self.assertIn("window.addEventListener('hashchange',refreshRemoteIfStale)", self.workflow)
        self.assertIn("document.visibilityState==='visible'", self.workflow)


if __name__ == "__main__":
    unittest.main()
