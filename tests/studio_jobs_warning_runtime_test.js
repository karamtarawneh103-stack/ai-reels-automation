const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const sandbox = { window: {}, document: { getElementById: () => null }, URL, Date, Set, Map };
vm.runInNewContext(fs.readFileSync('control_api/static/js/studio_workflow.js', 'utf8'), sandbox);
const warn = sandbox.window.HTStudioWorkflow.jobWarning;
const now = Date.parse('2026-12-19T18:00:00.000Z');

const uncertain = warn({ status: 'uncertain' }, now);
assert.match(uncertain, /غير مؤكدة/);
assert.match(uncertain, /تحقق يدوياً/);
assert.match(uncertain, /لا تعاود النشر/);

// A post that exists on the platform is never presented as a plain failure.
const publishedWithWarning = sandbox.window.HTStudioWorkflow.publishedWithWarning;
for (const code of ['facebook_post_created_followup_failed', 'instagram_publish_succeeded_readback_failed']) {
  const job = { status: 'failed_permanent', error_code: code, platform_media_id: 'remote-1' };
  assert.equal(publishedWithWarning(job), true, code);
  const text = warn(job, now);
  assert.match(text, /نُشر المنشور فعلاً/);
  assert.match(text, /لا تعاود النشر/);
  assert.doesNotMatch(text, /فشل نهائي/);
}
assert.equal(publishedWithWarning({ status: 'failed_permanent', error_code: 'facebook_message_missing' }), false);
assert.equal(publishedWithWarning({ status: 'completed', error_code: 'facebook_post_created_followup_failed' }), false);
assert.equal(publishedWithWarning(null), false);

const permanent = warn({ status: 'failed_permanent' }, now);
assert.match(permanent, /فشل نهائي/);
assert.match(permanent, /المحاولات التلقائية/);

const stuckBeforePublish = warn({ status: 'preparing', execution_mode: 'live', locked_until: '2026-12-19T17:59:00.000Z', publish_started_at: null, attempts: 2, max_attempts: 5 }, now);
assert.match(stuckBeforePublish, /انتهى قفل التهيئة/);
assert.match(stuckBeforePublish, /لا توجد إعادة نشر تلقائية/);

const stuckAfterPublishStarted = warn({ status: 'preparing', execution_mode: 'live', locked_until: '2026-12-19T17:59:00.000Z', publish_started_at: '2026-12-19T17:58:00.000Z' }, now);
assert.match(stuckAfterPublishStarted, /بدأت عملية النشر/);
assert.match(stuckAfterPublishStarted, /لا تعاود النشر/);

assert.equal(warn({ status: 'preparing', execution_mode: 'live', locked_until: '2026-12-19T18:01:00.000Z' }, now), null);
assert.equal(warn({ status: 'preparing', execution_mode: 'dry_run', locked_until: '2026-12-19T17:59:00.000Z' }, now), null);
assert.equal(warn({ status: 'queued', execution_mode: 'live' }, now), null);

process.stdout.write('STUDIO_JOB_WARNING_RUNTIME_TESTS_OK\n');