import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { PGlite } = require("@electric-sql/pglite");

const db = new PGlite();
const migrationPath = new URL("../supabase/migrations/20261219000100_studio_durable_workflow.sql", import.meta.url);
const { readFile } = await import("node:fs/promises");
const migration = await readFile(migrationPath, "utf8");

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

// Execute the migration in statement-sized chunks so PL/pgSQL dollar-quoted
// function bodies are parsed independently by the embedded PostgreSQL engine.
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

console.log("PASS: manual DRY_RUN cancels queued and failed_retryable Facebook/Instagram jobs.");
await db.close();
