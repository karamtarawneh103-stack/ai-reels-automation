const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function makeDraft() {
  return {
    id: 'draft-1', title: 'Runtime test', updated_at: 'v1',
    asset_url: 'https://cdn.example/video.mp4',
    persistence_mode: 'supabase',
    payload_fingerprint: 'a'.repeat(64),
    payload: {
      master_text: 'copy', target_platforms: ['facebook'],
      scheduled_for: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
      media: { media_type: 'video', asset_id: null, has_public_url: true },
      variants: { facebook: { message: 'copy', post_type: 'video', link_url: null, first_comment: null } },
    },
  };
}

function makeReport(idempotencyKey, overrides = {}) {
  return {
    simulation_id: 'sim-runtime-1', idempotency_key: idempotencyKey, overall_status: 'completed',
    simulation_only: true, live_publish_ready: false, missing_permissions: ['pages_manage_posts'],
    external_side_effects: false, publish_attempted: false, external_network_requests: 0,
    database_writes: 0, retry_safe: true, persistence_mode: 'none',
    approval: { status: 'dry_run_completed', completed_at: new Date().toISOString() },
    results: [{ status: 'simulated', summary: 'simulation complete', steps: [{ external_call: false }] }],
    ...overrides,
  };
}

function harness(runDryRun) {
  const store = new Map();
  const draft = makeDraft();
  const approval = {
    id: 'approval-1', draft_id: 'draft-1', payload_fingerprint: draft.payload_fingerprint,
    idempotency_key: 'key-1', preflight_checked_at: new Date().toISOString(),
    scheduled_for: draft.payload.scheduled_for, target_platforms: ['facebook'],
    status: 'pending', created_at: new Date().toISOString(), approved_at: null, completed_at: null,
  };
  const sandbox = {
    window: {
      HTStudioComposer: {
        runDryRun,
        requestApi: async (path, options = {}) => {
          if (path === '/api/v1/studio/workflow-state') return new Promise(() => {});
          if (path.endsWith('/draft-1/approval')) return { approval: { ...approval } };
          if (path.endsWith('/approval-1/decision')) {
            const body = JSON.parse(options.body || '{}');
            if (body.decision === 'approved') {
              approval.status = 'approved';
              approval.approved_at = new Date().toISOString();
              approval.preflight_checked_at = new Date().toISOString();
            } else {
              approval.status = 'rejected';
              approval.completed_at = new Date().toISOString();
            }
            return { approval: { ...approval } };
          }
          throw new Error('unexpected API request: ' + path);
        },
      },
    },
    URL,
    document: { getElementById: () => null },
    localStorage: { getItem: key => store.get(key) || null, setItem: (key, value) => store.set(key, value) },
    HTStudioDrafts: { list: () => [draft] },
  };
  vm.runInNewContext(fs.readFileSync('control_api/static/js/studio_payload.js', 'utf8'), sandbox);
  sandbox.HTStudioPayload = sandbox.window.HTStudioPayload;
  vm.runInNewContext(fs.readFileSync('control_api/static/js/studio_workflow.js', 'utf8'), sandbox);
  return { workflow: sandbox.window.HTStudioWorkflow, store, draft, approval };
}

function makePreflight(draft) {
  return {
    overall_status: 'ready_for_dry_run',
    payload_fingerprint: draft.payload_fingerprint,
    idempotency_key: 'key-1',
    results: [{ status: 'ready_for_dry_run', simulation_ready: true, missing_permissions: ['pages_manage_posts'], checks: [] }],
  };
}

async function prepare(workflow, draft) {
  workflow.setUser('owner-A');
  workflow.recordPreflight('draft-1', makePreflight(draft), 'v1');
  const approval = await workflow.requestApproval('draft-1');
  await workflow.approve(approval.id);
  return approval;
}

async function testInflightLockAndOwnerSwitch() {
  let resolve;
  let calls = 0;
  const h = harness(() => { calls += 1; return new Promise(done => { resolve = done; }); });
  const approval = await prepare(h.workflow, h.draft);
  const first = h.workflow.dryRun(approval.id);
  await assert.rejects(h.workflow.dryRun(approval.id), /\u0642\u064a\u062f \u0627\u0644\u062a\u0646\u0641\u064a\u0630/);
  assert.equal(calls, 1);
  h.workflow.setUser('owner-B');
  resolve(makeReport('key-1'));
  await assert.rejects(first, /\u062a\u063a\u064a\u0631 \u0627\u0644\u0645\u0633\u062a\u062e\u062f\u0645/);
  const ownerA = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(ownerA.approvals[0].status, 'approved');
  assert.equal(h.store.has('ht_studio_workflow_v1:owner-B'), false);
}

async function testFingerprintChangeDuringRequest() {
  let resolve;
  const h = harness(() => new Promise(done => { resolve = done; }));
  const approval = await prepare(h.workflow, h.draft);
  const pending = h.workflow.dryRun(approval.id);
  h.draft.payload.master_text = 'changed while waiting';
  resolve(makeReport('key-1'));
  await assert.rejects(pending, /\u062a\u063a\u064a\u0631\u062a \u0627\u0644\u062c\u0644\u0633\u0629 \u0623\u0648 \u0627\u0644\u0645\u0633\u0648\u062f\u0629/);
  const state = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(state.approvals[0].status, 'approved');
}

async function testSuccessfulSimulationTransition() {
  const h = harness(async () => makeReport('key-1'));
  const approval = await prepare(h.workflow, h.draft);
  const result = await h.workflow.dryRun(approval.id);
  assert.equal(result.simulation_only, true);
  const state = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(state.approvals[0].status, 'dry_run_completed');
  assert.equal(state.approvals[0].simulation_id, 'sim-runtime-1');
  assert.equal(state.approvals[0].live_publish_ready, false);
}

async function testNetworkFailureLeavesApprovalRetryable() {
  const h = harness(async () => { throw new Error('temporary network failure'); });
  const approval = await prepare(h.workflow, h.draft);
  await assert.rejects(h.workflow.dryRun(approval.id), /temporary network failure/);
  const state = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(state.approvals[0].status, 'approved');
}

async function testBlockedSimulationDoesNotMarkApprovalCompleted() {
  const blocked = makeReport('key-1', {
    overall_status: 'blocked',
    results: [{ status: 'blocked', steps: [] }],
  });
  const h = harness(async () => blocked);
  const approval = await prepare(h.workflow, h.draft);
  await assert.rejects(h.workflow.dryRun(approval.id), /\u0646\u062a\u064a\u062c\u0629 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629 \u063a\u064a\u0631 \u0645\u0643\u062a\u0645\u0644\u0629/);
  const state = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(state.approvals[0].status, 'approved');
}

function testMediaFingerprintUsesStableAssetIdentity() {
  const sandbox = { window: {}, URL };
  vm.runInNewContext(fs.readFileSync('control_api/static/js/studio_payload.js', 'utf8'), sandbox);
  const payload = {
    master_text: 'stable copy', target_platforms: ['facebook'],
    media: { media_type: 'video', asset_id: 'asset-123', has_public_url: false },
    variants: { facebook: { message: 'stable copy', post_type: 'video' } },
  };
  const first = sandbox.window.HTStudioPayload.fingerprint(payload, 'https://project.supabase.co/storage/v1/object/sign/studio-media/a.mp4?token=first');
  const renewed = sandbox.window.HTStudioPayload.fingerprint(payload, 'https://project.supabase.co/storage/v1/object/sign/studio-media/a.mp4?token=renewed');
  assert.equal(first, renewed, 'signed URL rotation must not change the content fingerprint');
  const changed = JSON.parse(JSON.stringify(payload));
  changed.media.asset_id = 'asset-456';
  assert.notEqual(first, sandbox.window.HTStudioPayload.fingerprint(changed, 'https://project.supabase.co/storage/v1/object/sign/studio-media/a.mp4?token=third'));
}

(async () => {
  await testInflightLockAndOwnerSwitch();
  await testFingerprintChangeDuringRequest();
  await testSuccessfulSimulationTransition();
  await testNetworkFailureLeavesApprovalRetryable();
  await testBlockedSimulationDoesNotMarkApprovalCompleted();
  testMediaFingerprintUsesStableAssetIdentity();
  process.stdout.write('STUDIO_WORKFLOW_RUNTIME_RACE_AND_RETRY_TESTS_OK\n');
})().catch(error => { process.stderr.write(String(error.stack || error)); process.exitCode = 1; });
