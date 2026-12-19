import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { PGlite } = require("@electric-sql/pglite");

const db = new PGlite();
const { readFile } = await import("node:fs/promises");
const migrationPaths = [
  new URL("../supabase/migrations/20261219000100_studio_durable_workflow.sql", import.meta.url),
  new URL("../supabase/migrations/20261219142655_studio_live_auto_approval.sql", import.meta.url),
];

await db.exec(`
  CREATE ROLE anon;
  CREATE ROLE authenticated;
  CREATE ROLE service_role;
  CREATE SCHEMA auth;
  CREATE TABLE auth.users (id uuid PRIMARY KEY);
  CREATE TABLE public.studio_media_assets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id uuid NOT NULL REFERENCES auth.users(id),
    storage_path text NOT NULL,
    original_filename text NOT NULL,
    media_type text NOT NULL,
    mime_type text NOT NULL,
    size_bytes bigint NOT NULL,
    status text NOT NULL DEFAULT 'upload_pending',
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
  );
  CREATE TABLE public.studio_publish_jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    group_id uuid NOT NULL,
    owner_user_id uuid NOT NULL REFERENCES auth.users(id),
    platform text NOT NULL CHECK (platform IN ('youtube', 'facebook', 'instagram')),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 16 AND 128),
    payload jsonb NOT NULL,
    media_asset_id uuid NULL REFERENCES public.studio_media_assets(id),
    status text NOT NULL DEFAULT 'queued'
      CHECK (status IN ('queued', 'preparing', 'publishing', 'succeeded', 'failed_retryable', 'failed_permanent', 'uncertain')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    locked_until timestamptz NULL,
    publish_started_at timestamptz NULL,
    platform_media_id text NULL,
    platform_post_url text NULL,
    error_code text NULL,
    error_message text NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz NULL,
    CONSTRAINT studio_publish_jobs_idempotency_unique
      UNIQUE (owner_user_id, idempotency_key, platform)
  );
`);

// Execute both additive migrations in statement-sized chunks so PL/pgSQL
// dollar-quoted function bodies are parsed independently by PGlite.
for (const migrationPath of migrationPaths) {
  const migration = await readFile(migrationPath, "utf8");
  const functionPattern = /create or replace function public\\.[\\s\\S]*?\\$function\\$;/gi;
  const functionStatements = [...migration.matchAll(functionPattern)];
  let cursor = 0;
  for (const match of functionStatements) {
    const precedingDdl = migration.slice(cursor, match.index);
    if (precedingDdl.trim()) await db.exec(precedingDdl);
    await db.exec(match[0]);
    cursor = match.index + match[0].length;
  }
  if (cursor < migration.length) await db.exec(migration.slice(cursor));
}

const owner = "00000000-0000-4000-8000-000000000001";
await db.query("INSERT INTO auth.users(id) VALUES ($1)", [owner]);

const scheduledFor = new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString();
const payload = {
  master_text: "PGlite failed_retryable cancellation test",
  target_platforms: ["facebook", "instagram"],
  scheduled_for: scheduledFor,
  media: { asset_id: null },
};
const fingerprint = "a".repeat(64);
const preflightKey = "b".repeat(64);
const approvalKey = "c".repeat(64);

await db.query(
  `SELECT public.save_studio_draft($1, $2, $3, $4::jsonb, $5, $6, $7)`,
  [owner, "draft-failed-retryable", "PGlite cancellation", JSON.stringify(payload), null, null, fingerprint],
);

const approval = await db.query(
  `SELECT public.create_studio_approval(
     $1, $2, $3, $4, $5, $6::timestamptz, $7::timestamptz, $8::text[]
   ) AS result`,
  [owner, "draft-failed-retryable", fingerprint, preflightKey, approvalKey, new Date().toISOString(), scheduledFor, ["facebook", "instagram"]],
);

await db.query(
  `SELECT public.decide_studio_approval($1, $2::uuid, 'approved', $3::timestamptz, NULL)`,
  [owner, approval.rows[0].result.id, new Date().toISOString()],
);

const jobs = await db.query(
  `SELECT id, platform FROM public.studio_publish_jobs
    WHERE owner_user_id = $1 AND approval_id = $2::uuid
    ORDER BY platform`,
  [owner, approval.rows[0].result.id],
);
if (jobs.rows.length !== 2) throw new Error("Expected one approved job per Facebook/Instagram target.");

await db.query(
  `UPDATE public.studio_publish_jobs
      SET status = 'failed_retryable',
          locked_until = NULL,
          error_code = 'temporary_error'
    WHERE id = $1::uuid`,
  [jobs.rows.find((job) => job.platform === "facebook").id],
);

const result = await db.query(
  `SELECT public.complete_studio_dry_run($1, $2::uuid, $3) AS result`,
  [owner, approval.rows[0].result.id, "manual-dry-run-failed-retryable-test"],
);
if (result.rows[0].result.status !== "dry_run_completed") {
  throw new Error("Manual DRY_RUN did not complete.");
}

const finalJobs = await db.query(
  `SELECT status, error_code
     FROM public.studio_publish_jobs
    WHERE owner_user_id = $1 AND approval_id = $2::uuid`,
  [owner, approval.rows[0].result.id],
);
if (
  finalJobs.rows.length !== 2 ||
  finalJobs.rows.some(
    (job) => job.status !== "cancelled" || job.error_code !== "completed_via_manual_dry_run",
  )
) {
  throw new Error("Manual DRY_RUN did not cancel both queued and failed_retryable jobs.");
}

// Live/manual mode: the owner must explicitly configure both publish targets.
const allWeekdays = [0, 1, 2, 3, 4, 5, 6];
const anySlot = [{ local_time: "00:00", weekdays: allWeekdays }];
async function saveSchedule(targetKey, mode, approvalMode, enabled = true, nextRunAt = null) {
  const result = await db.query(
    `SELECT public.save_studio_automation_schedule(
       $1, $2, $3, $4, $5, true, 'Asia/Amman', $6::jsonb, $7::timestamptz
     ) AS result`,
    [owner, targetKey, enabled, mode, approvalMode, JSON.stringify(anySlot), nextRunAt],
  );
  return result.rows[0].result.schedule_id;
}
async function createApproval({
  draftId,
  targetPlatforms,
  scheduledFor: when,
  fingerprint: fp,
  preflightKey: pfKey,
  approvalKey: apKey,
}) {
  const draftPayload = {
    master_text: `PGlite approval ${draftId}`,
    target_platforms: targetPlatforms,
    scheduled_for: when,
    media: { asset_id: null },
  };
  await db.query(
    `SELECT public.save_studio_draft($1, $2, $3, $4::jsonb, $5, $6, $7)`,
    [owner, draftId, `PGlite ${draftId}`, JSON.stringify(draftPayload), null, null, fp],
  );
  const result = await db.query(
    `SELECT public.create_studio_approval(
       $1, $2, $3, $4, $5, $6::timestamptz, $7::timestamptz, $8::text[]
     ) AS result`,
    [owner, draftId, fp, pfKey, apKey, new Date().toISOString(), when, targetPlatforms],
  );
  return result.rows[0].result.id;
}

const liveScheduledFor = new Date(Date.now() + 1500).toISOString();
await saveSchedule("facebook_news_publish", "live", "manual", true, liveScheduledFor);
await saveSchedule("instagram_reels_publish", "live", "manual", true, liveScheduledFor);
const liveApprovalId = await createApproval({
  draftId: "pgl-live-manual",
  targetPlatforms: ["facebook", "instagram"],
  scheduledFor: liveScheduledFor,
  fingerprint: "d".repeat(64),
  preflightKey: "e".repeat(64),
  approvalKey: "f".repeat(64),
});
await db.query(
  `SELECT public.decide_studio_approval_with_schedule_mode(
     $1, $2::uuid, 'approved', $3::timestamptz, 'owner approved live'
   )`,
  [owner, liveApprovalId, new Date().toISOString()],
);
const liveJobs = await db.query(
  `SELECT id, platform, execution_mode, payload ->> 'execution_mode' AS snapshot_mode
     FROM public.studio_publish_jobs
    WHERE owner_user_id = $1 AND approval_id = $2::uuid
    ORDER BY platform`,
  [owner, liveApprovalId],
);
if (
  liveJobs.rows.length !== 2 ||
  liveJobs.rows.some((job) => job.execution_mode !== "live" || job.snapshot_mode !== "live")
) {
  throw new Error("Manual approval did not bind live execution mode into both immutable snapshots.");
}
await new Promise((resolve) => setTimeout(resolve, 1700));
for (const job of liveJobs.rows) {
  const claimed = await db.query(
    `SELECT * FROM public.claim_studio_publish_job($1, $2::uuid)`,
    [owner, job.id],
  );
  if (claimed.rows.length !== 1 || claimed.rows[0].execution_mode !== "live") {
    throw new Error(`Live job was not claimable for ${job.platform}.`);
  }
  const { fencing_token: fencingToken } = claimed.rows[0];
  const started = await db.query(
    `SELECT public.mark_studio_publish_job_started($1, $2::uuid, $3) AS result`,
    [owner, job.id, fencingToken],
  );
  if (started.rows[0].result !== true) throw new Error("Live job did not enter publishing.");
  const finished = await db.query(
    `SELECT public.finish_studio_publish_job(
       $1, $2::uuid, $3, 'completed', $4, $5, NULL
     ) AS result`,
    [owner, job.id, fencingToken, `remote-${job.platform}`, `https://social.example.invalid/${job.platform}/remote`],
  );
  if (finished.rows[0].result !== true) throw new Error("Live job finish was rejected.");
  const currentApproval = await db.query(
    `SELECT status FROM public.studio_approvals WHERE id = $1::uuid`,
    [liveApprovalId],
  );
  if (job.platform === "facebook" && currentApproval.rows[0].status !== "approved") {
    throw new Error("Approval closed before the second platform completed.");
  }
}
const liveFinal = await db.query(
  `SELECT status FROM public.studio_approvals WHERE id = $1::uuid`,
  [liveApprovalId],
);
if (liveFinal.rows[0].status !== "completed") {
  throw new Error("Live approval did not become completed after both platforms finished.");
}

const autoScheduledFor = new Date(Date.now() + 1500).toISOString();
await saveSchedule("facebook_news_publish", "live", "auto", true, autoScheduledFor);
const autoApprovalId = await createApproval({
  draftId: "pgl-auto-approved",
  targetPlatforms: ["facebook"],
  scheduledFor: autoScheduledFor,
  fingerprint: "1".repeat(64),
  preflightKey: "2".repeat(64),
  approvalKey: "3".repeat(64),
});
const autoResult = await db.query(
  `SELECT public.auto_approve_studio_approval($1, $2::uuid) AS result`,
  [owner, autoApprovalId],
);
if (autoResult.rows[0].result.auto_approved !== true) {
  throw new Error("Automatic approval did not return auto_approved=true.");
}
const autoEvent = await db.query(
  `SELECT event_type FROM public.studio_workflow_events
    WHERE owner_user_id = $1 AND approval_id = $2::uuid AND event_type = 'auto_approved'`,
  [owner, autoApprovalId],
);
if (autoEvent.rows.length !== 1) throw new Error("Automatic approval audit event is missing.");
const autoJobs = await db.query(
  `SELECT execution_mode, payload ->> 'execution_mode' AS snapshot_mode
     FROM public.studio_publish_jobs
    WHERE owner_user_id = $1 AND approval_id = $2::uuid`,
  [owner, autoApprovalId],
);
if (
  autoJobs.rows.length !== 1 ||
  autoJobs.rows[0].execution_mode !== "live" ||
  autoJobs.rows[0].snapshot_mode !== "live"
) {
  throw new Error("Automatic approval did not preserve the configured DRY_RUN mode.");
}

await new Promise((resolve) => setTimeout(resolve, 1700));
const autoJob = await db.query(
  `SELECT id FROM public.studio_publish_jobs
    WHERE owner_user_id = $1 AND approval_id = $2::uuid`,
  [owner, autoApprovalId],
);
const autoClaim = await db.query(
  `SELECT * FROM public.claim_studio_publish_job($1, $2::uuid)`,
  [owner, autoJob.rows[0].id],
);
if (autoClaim.rows.length !== 1 || autoClaim.rows[0].execution_mode !== "live") {
  throw new Error("Auto-approved LIVE job was not claimable with its provenance event.");
}
const autoStarted = await db.query(
  `SELECT public.mark_studio_publish_job_started($1, $2::uuid, $3) AS result`,
  [owner, autoJob.rows[0].id, autoClaim.rows[0].fencing_token],
);
if (autoStarted.rows[0].result !== true) {
  throw new Error("Auto-approved LIVE job did not pass the defensive trigger.");
}
const autoFinished = await db.query(
  `SELECT public.finish_studio_publish_job(
     $1, $2::uuid, $3, 'completed', $4, $5, NULL
   ) AS result`,
  [owner, autoJob.rows[0].id, autoClaim.rows[0].fencing_token, "remote-auto", "https://social.example.invalid/auto"],
);
if (autoFinished.rows[0].result !== true) throw new Error("Auto-approved LIVE job did not finish.");
const autoApprovalFinal = await db.query(
  `SELECT status FROM public.studio_approvals WHERE id = $1::uuid`,
  [autoApprovalId],
);
if (autoApprovalFinal.rows[0].status !== "completed") {
  throw new Error("Auto-approved LIVE approval did not close after its only target completed.");
}

const mixedScheduledFor = new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString();
await saveSchedule("facebook_news_publish", "live", "manual", true, mixedScheduledFor);
await saveSchedule("instagram_reels_publish", "dry_run", "manual", true, mixedScheduledFor);
const mixedApprovalId = await createApproval({
  draftId: "pgl-mixed-mode",
  targetPlatforms: ["facebook", "instagram"],
  scheduledFor: mixedScheduledFor,
  fingerprint: "4".repeat(64),
  preflightKey: "5".repeat(64),
  approvalKey: "6".repeat(64),
});
let mixedRejected = false;
try {
  await db.query(
    `SELECT public.decide_studio_approval_with_schedule_mode(
       $1, $2::uuid, 'approved', $3::timestamptz, 'mixed mode test'
     )`,
    [owner, mixedApprovalId, new Date().toISOString()],
  );
} catch {
  mixedRejected = true;
}
if (!mixedRejected) throw new Error("Mixed platform execution modes were not rejected.");
const mixedState = await db.query(
  `SELECT status FROM public.studio_approvals WHERE id = $1::uuid`,
  [mixedApprovalId],
);
if (mixedState.rows[0].status !== "pending") {
  throw new Error("Mixed-mode rejection did not roll back the approval transaction.");
}

const privilegeCheck = await db.query(
  `SELECT
     has_function_privilege('anon', 'public.auto_approve_studio_approval(uuid,uuid)', 'EXECUTE') AS anon_can_execute,
     has_function_privilege('service_role', 'public.auto_approve_studio_approval(uuid,uuid)', 'EXECUTE') AS service_can_execute,
     (SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = 'public.auto_approve_studio_approval(uuid,uuid)'::regprocedure) AS function_owner`,
);
if (
  privilegeCheck.rows[0].anon_can_execute !== false ||
  privilegeCheck.rows[0].service_can_execute !== true ||
  privilegeCheck.rows[0].function_owner !== "postgres"
) {
  throw new Error("Automatic approval function ownership or grants are unsafe.");
}

await db.exec(
  "CREATE OR REPLACE FUNCTION public.claim_studio_publish_job(p_lock_seconds integer DEFAULT 900) " +
  "RETURNS integer LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$ SELECT 1 $$;"
);
const cleanupMigration = await readFile(
  new URL("../supabase/migrations/20261219145008_drop_legacy_claim_studio_publish_job.sql", import.meta.url),
  "utf8",
);
await db.exec(cleanupMigration);
const legacyClaimCheck = await db.query(
  "SELECT to_regprocedure('public.claim_studio_publish_job(integer)')::text AS legacy_signature, " +
  "to_regprocedure('public.claim_studio_publish_job(uuid,uuid)')::text AS scoped_signature",
);
if (legacyClaimCheck.rows[0].legacy_signature !== null || !legacyClaimCheck.rows[0].scoped_signature) {
  throw new Error("Legacy global claim overload was not removed or owner-scoped claim overload changed.");
}
console.log("PASS: manual DRY_RUN cancellation, live manual completion, auto_approved audit, mixed-mode rejection, security grants, and legacy claim cleanup.");
await db.close();

[Shellway operation op_mxukpoup2004578a: completed · sha256 ff46de91cd31aed4… · WebSocket]