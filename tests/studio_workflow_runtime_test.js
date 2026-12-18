const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function makeDraft() {
  return {
    id: 'draft-1', title: 'Runtime test', updated_at: 'v1', asset_url: 'https://cdn.example/video.mp4',
    payload: {
      master_text: 'copy', target_platforms: ['facebook'],
      scheduled_for: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
      media: { media_type: 'video', has_public_url: true },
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
    results: [{ status: 'simulated', summary: 'simulation complete', steps: [{ external_call: false }] }],
    ...overrides,
  };
}

function harness(runDryRun) {
  const store = new Map();
  const draft = makeDraft();
  const sandbox = {
    window: { HTStudioComposer: { runDryRun } }, URL,
    document: { getElementById: () => null },
    localStorage: { getItem: key => store.get(key) || null, setItem: (key, value) => store.set(key, value) },
    HTStudioDrafts: { list: () => [draft] },
  };
  vm.runInNewContext(fs.readFileSync('control_api/static/js/studio_payload.js', 'utf8'), sandbox);
  sandbox.HTStudioPayload = sandbox.window.HTStudioPayload;
  vm.runInNewContext(fs.readFileSync('control_api/static/js/studio_workflow.js', 'utf8'), sandbox);
  return { workflow: sandbox.window.HTStudioWorkflow, store, draft };
}

function prepare(workflow) {
  workflow.setUser('owner-A');
  workflow.recordPreflight('draft-1', {
    idempotency_key: 'key-1', results: [{ status: 'blocked_needs_permission', simulation_ready: true, missing_permissions: ['pages_manage_posts'], checks: [] }],
  }, 'v1');
  const approval = workflow.requestApproval('draft-1');
  workflow.approve(approval.id);
  return approval;
}

async function testInflightLockAndOwnerSwitch() {
  let resolve;
  let calls = 0;
  const h = harness(() => { calls += 1; return new Promise(done => { resolve = done; }); });
  const approval = prepare(h.workflow);
  const first = h.workflow.dryRun(approval.id);
  await assert.rejects(h.workflow.dryRun(approval.id), /قيد التنفيذ/);
  assert.equal(calls, 1);
  h.workflow.setUser('owner-B');
  resolve(makeReport('key-1'));
  await assert.rejects(first, /تغير المستخدم/);
  const ownerA = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(ownerA.approvals[0].status, 'approved');
  assert.equal(h.store.has('ht_studio_workflow_v1:owner-B'), false);
}

async function testFingerprintChangeDuringRequest() {
  let resolve;
  const h = harness(() => new Promise(done => { resolve = done; }));
  const approval = prepare(h.workflow);
  const pending = h.workflow.dryRun(approval.id);
  h.draft.payload.master_text = 'changed while waiting';
  resolve(makeReport('key-1'));
  await assert.rejects(pending, /تغيرت الجلسة أو المسودة/);
  const state = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(state.approvals[0].status, 'approved');
}

async function testSuccessfulSimulationTransition() {
  const h = harness(async () => makeReport('key-1'));
  const approval = prepare(h.workflow);
  const result = await h.workflow.dryRun(approval.id);
  assert.equal(result.simulation_only, true);
  const state = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(state.approvals[0].status, 'dry_run_completed');
  assert.equal(state.approvals[0].simulation_id, 'sim-runtime-1');
  assert.equal(state.approvals[0].live_publish_ready, false);
}

async function testNetworkFailureLeavesApprovalRetryable() {
  const h = harness(async () => { throw new Error('temporary network failure'); });
  const approval = prepare(h.workflow);
  await assert.rejects(h.workflow.dryRun(approval.id), /temporary network failure/);
  const state = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(state.approvals[0].status, 'approved');
}

async function testBlockedSimulationRelocksPreflight() {
  const blocked = makeReport('key-1', {
    overall_status: 'blocked',
    preflight: { simulation_status: 'blocked', results: [{ status: 'blocked_validation_error', checks: [{ severity: 'error', code: 'media_invalid' }] }] },
    results: [{ status: 'blocked', steps: [] }],
  });
  const h = harness(async () => blocked);
  const approval = prepare(h.workflow);
  await assert.rejects(h.workflow.dryRun(approval.id), /المحاكاة محجوبة/);
  const state = JSON.parse(h.store.get('ht_studio_workflow_v1:owner-A'));
  assert.equal(state.approvals[0].status, 'preflight_blocked');
  assert.equal(state.preflights['draft-1'].ready, false);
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
  await testBlockedSimulationRelocksPreflight();
  testMediaFingerprintUsesStableAssetIdentity();
  process.stdout.write('STUDIO_WORKFLOW_RUNTIME_RACE_AND_RETRY_TESTS_OK\n');
})().catch(error => { process.stderr.write(String(error.stack || error)); process.exitCode = 1; });
