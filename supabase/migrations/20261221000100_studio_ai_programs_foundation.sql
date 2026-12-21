-- HT STUDIO PR-A: AI Automation Programs, Topic Queue & Execution Logs
-- Additive only: does NOT alter or delete any existing tables or rows.
-- DO NOT apply to production until PR-A is reviewed and approved by the owner.
--
-- SECURITY NOTE ON service_role:
--   Supabase service_role bypasses RLS by design. Backend APIs using service_role
--   MUST explicitly scope every query by owner_user_id and enforce
--   evaluate_publish_authorization() before any live publish. Composite foreign
--   keys (owner_user_id, program_id) provide an additional database-level guard
--   against accidental cross-owner linking even under service_role.

BEGIN;

-- Trigger helper for automatic updated_at maintenance
CREATE OR REPLACE FUNCTION public.set_studio_ai_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

-- 1. AI Automation Programs (owner-scoped; safe defaults: dry_run + manual + require_approval=true)
CREATE TABLE IF NOT EXISTS public.studio_ai_programs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id uuid NOT NULL,
    name text NOT NULL CHECK (char_length(trim(name)) BETWEEN 2 AND 120),
    description text NOT NULL DEFAULT '',
    enabled boolean NOT NULL DEFAULT false,
    execution_mode text NOT NULL DEFAULT 'dry_run'
        CHECK (execution_mode IN ('dry_run', 'live')),
    approval_mode text NOT NULL DEFAULT 'manual'
        CHECK (approval_mode IN ('manual', 'auto')),
    require_approval boolean NOT NULL DEFAULT true,
    content_source text NOT NULL DEFAULT 'fixed'
        CHECK (content_source IN ('fixed', 'user_topics', 'custom_prompt')),
    target_platforms text[] NOT NULL DEFAULT ARRAY['facebook']::text[]
        CHECK (
            array_length(target_platforms, 1) >= 1
            AND target_platforms <@ ARRAY['facebook', 'instagram', 'youtube']::text[]
        ),
    timezone text NOT NULL DEFAULT 'Asia/Amman',
    schedule_slots jsonb NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(schedule_slots) = 'array' AND jsonb_array_length(schedule_slots) <= 5),
    posts_per_day integer NOT NULL DEFAULT 1 CHECK (posts_per_day BETWEEN 1 AND 5),
    domain_focus text NOT NULL DEFAULT '',
    target_audience text NOT NULL DEFAULT '',
    tone text NOT NULL DEFAULT '',
    writing_style text NOT NULL DEFAULT '',
    custom_prompt text NOT NULL DEFAULT '',
    allowed_topics text[] NOT NULL DEFAULT ARRAY[]::text[],
    forbidden_topics text[] NOT NULL DEFAULT ARRAY[]::text[],
    required_hashtags text[] NOT NULL DEFAULT ARRAY[]::text[],
    cta_guidelines text NOT NULL DEFAULT '',
    platform_rules jsonb NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(platform_rules) = 'object'),
    last_run_at timestamptz NULL,
    last_success_at timestamptz NULL,
    next_run_at timestamptz NULL,
    last_error_code text NULL,
    last_error_detail text NULL,
    success_count integer NOT NULL DEFAULT 0 CHECK (success_count >= 0),
    failure_count integer NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_studio_ai_programs_owner_id UNIQUE (owner_user_id, id)
);

CREATE INDEX IF NOT EXISTS idx_studio_ai_programs_owner
    ON public.studio_ai_programs (owner_user_id, created_at DESC);

-- 2. Topic Queue per Program (prevents duplicate topics & cross-owner links)
CREATE TABLE IF NOT EXISTS public.studio_topic_queue (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id uuid NOT NULL,
    program_id uuid NOT NULL,
    title text NOT NULL CHECK (char_length(trim(title)) BETWEEN 2 AND 240),
    main_topic text NOT NULL DEFAULT '',
    notes text NOT NULL DEFAULT '',
    topic_fingerprint text NOT NULL,
    priority integer NOT NULL DEFAULT 100 CHECK (priority BETWEEN 1 AND 1000),
    status text NOT NULL DEFAULT 'new'
        CHECK (status IN ('new', 'used', 'postponed')),
    used_at timestamptz NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_user_id, program_id, topic_fingerprint),
    CONSTRAINT fk_studio_topic_queue_owner_program
        FOREIGN KEY (owner_user_id, program_id)
        REFERENCES public.studio_ai_programs (owner_user_id, id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_studio_topic_queue_pick
    ON public.studio_topic_queue (owner_user_id, program_id, status, priority ASC, created_at ASC);

-- 3. Execution Logs (append-only for users; idempotency_key prevents duplicate retries)
CREATE TABLE IF NOT EXISTS public.studio_program_execution_logs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id uuid NOT NULL,
    program_id uuid NOT NULL,
    topic_id uuid NULL REFERENCES public.studio_topic_queue(id) ON DELETE SET NULL,
    idempotency_key text NOT NULL CHECK (char_length(trim(idempotency_key)) BETWEEN 8 AND 160),
    status text NOT NULL
        CHECK (status IN ('draft', 'ai_generated', 'preflight', 'pending_approval', 'scheduled', 'published', 'failed', 'skipped')),
    execution_mode text NOT NULL DEFAULT 'dry_run'
        CHECK (execution_mode IN ('dry_run', 'live')),
    approval_verified boolean NOT NULL DEFAULT false,
    payload_fingerprint text NULL,
    summary text NOT NULL DEFAULT '',
    error_code text NULL,
    error_detail text NULL,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(metadata) = 'object'),
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz NULL,
    UNIQUE (owner_user_id, program_id, idempotency_key),
    CONSTRAINT fk_studio_program_logs_owner_program
        FOREIGN KEY (owner_user_id, program_id)
        REFERENCES public.studio_ai_programs (owner_user_id, id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_studio_program_logs_owner
    ON public.studio_program_execution_logs (owner_user_id, program_id, started_at DESC);

-- Automatic updated_at triggers
DROP TRIGGER IF EXISTS trg_studio_ai_programs_updated_at ON public.studio_ai_programs;
CREATE TRIGGER trg_studio_ai_programs_updated_at
    BEFORE UPDATE ON public.studio_ai_programs
    FOR EACH ROW
    EXECUTE FUNCTION public.set_studio_ai_updated_at();

DROP TRIGGER IF EXISTS trg_studio_topic_queue_updated_at ON public.studio_topic_queue;
CREATE TRIGGER trg_studio_topic_queue_updated_at
    BEFORE UPDATE ON public.studio_topic_queue
    FOR EACH ROW
    EXECUTE FUNCTION public.set_studio_ai_updated_at();

-- Enable strict owner-scoped RLS on all three tables
ALTER TABLE public.studio_ai_programs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.studio_topic_queue ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.studio_program_execution_logs ENABLE ROW LEVEL SECURITY;

-- Explicitly revoke direct access from anon role (defense-in-depth)
REVOKE ALL ON TABLE public.studio_ai_programs FROM anon;
REVOKE ALL ON TABLE public.studio_topic_queue FROM anon;
REVOKE ALL ON TABLE public.studio_program_execution_logs FROM anon;

-- Ensure authenticated role cannot UPDATE or DELETE execution logs at privilege level either
REVOKE UPDATE, DELETE ON TABLE public.studio_program_execution_logs FROM authenticated;
GRANT SELECT, INSERT ON TABLE public.studio_program_execution_logs TO authenticated;

DO $$
BEGIN
    -- studio_ai_programs: owner-only for authenticated users
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'studio_ai_programs' AND policyname = 'studio_ai_programs_owner_all'
    ) THEN
        CREATE POLICY studio_ai_programs_owner_all
            ON public.studio_ai_programs
            FOR ALL
            TO authenticated
            USING (auth.uid() = owner_user_id)
            WITH CHECK (auth.uid() = owner_user_id);
    END IF;

    -- studio_topic_queue: owner-only for authenticated users
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'studio_topic_queue' AND policyname = 'studio_topic_queue_owner_all'
    ) THEN
        CREATE POLICY studio_topic_queue_owner_all
            ON public.studio_topic_queue
            FOR ALL
            TO authenticated
            USING (auth.uid() = owner_user_id)
            WITH CHECK (auth.uid() = owner_user_id);
    END IF;

    -- studio_program_execution_logs: append-only (SELECT + INSERT only for authenticated owner)
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'studio_program_execution_logs' AND policyname = 'studio_program_execution_logs_owner_select'
    ) THEN
        CREATE POLICY studio_program_execution_logs_owner_select
            ON public.studio_program_execution_logs
            FOR SELECT
            TO authenticated
            USING (auth.uid() = owner_user_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'studio_program_execution_logs' AND policyname = 'studio_program_execution_logs_owner_insert'
    ) THEN
        CREATE POLICY studio_program_execution_logs_owner_insert
            ON public.studio_program_execution_logs
            FOR INSERT
            TO authenticated
            WITH CHECK (auth.uid() = owner_user_id);
    END IF;
END $$;

COMMIT;
