const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('control_api/static/js/studio_workflow.js', 'utf8');
const match = source.match(/async function saveAutomationSchedule[\s\S]*?\n}/);
assert.ok(match, 'saveAutomationSchedule must exist');

function createHarness({currentMode='dry_run', accepted=true, fail=false}={}) {
  let confirms = 0;
  const calls = [];
  const mode = {value: 'live'};
  const card = {
    dataset: {currentMode, currentApprovalMode: 'manual', currentEnabled: 'false'},
    querySelector(selector) {
      if (selector === '[data-schedule-enabled]') return {checked: true};
      if (selector === '[data-schedule-mode]') return mode;
      if (selector === '[data-approval-mode]') return {value: 'manual'};
      return null;
    },
    querySelectorAll() { return [{value: '09:00'}]; },
  };
  const sandbox = {
    window: {HTStudioComposer: {requestApi: async (path, options) => {
      calls.push({path, options});
      if (fail) throw new Error('network failed');
      return {ok: true};
    }}},
    confirm: () => { confirms += 1; return accepted; },
    encodeURIComponent, JSON, String,
    loadRemoteWorkflow: async () => {},
  };
  vm.runInNewContext(match[0] + '\nthis.saveAutomationSchedule=saveAutomationSchedule;', sandbox);
  return {save: sandbox.saveAutomationSchedule, card, mode, calls, confirms: () => confirms};
}

(async () => {
  const accepted = createHarness({accepted: true});
  assert.equal(await accepted.save('facebook_news_publish', accepted.card), true);
  assert.equal(accepted.confirms(), 1);
  assert.equal(accepted.calls.length, 1);
  assert.equal(accepted.card.dataset.currentMode, 'live');
  assert.equal(JSON.parse(accepted.calls[0].options.body).require_approval, true);

  const cancelled = createHarness({accepted: false});
  assert.equal(await cancelled.save('facebook_news_publish', cancelled.card), false);
  assert.equal(cancelled.confirms(), 1);
  assert.equal(cancelled.calls.length, 0);
  assert.equal(cancelled.mode.value, 'dry_run');
  assert.equal(cancelled.card.dataset.currentMode, 'dry_run');

  const alreadyLive = createHarness({currentMode: 'live'});
  assert.equal(await alreadyLive.save('facebook_news_publish', alreadyLive.card), true);
  assert.equal(alreadyLive.confirms(), 0);
  assert.equal(alreadyLive.calls.length, 1);
  assert.equal(alreadyLive.card.dataset.currentMode, 'live');

  const failed = createHarness({fail: true});
  await assert.rejects(failed.save('facebook_news_publish', failed.card), /network failed/);
  assert.equal(failed.card.dataset.currentMode, 'dry_run');
  assert.equal(failed.calls.length, 1);

  process.stdout.write('STUDIO_SCHEDULE_LIVE_CONFIRM_RUNTIME_TESTS_OK\n');
})().catch(error => { process.stderr.write(String(error.stack || error)); process.exitCode = 1; });
