-- HT STUDIO durable drafts, approvals, automation schedules, and fenced queue claims.
-- Additive only. This migration must be reviewed against production migration history
-- before any production application. No source repository workflows are changed here.

begin;

-- Durable drafts. TEXT ids preserve the existing browser draft id fallback
-- format (draft-<timestamp>-<random>) as well as UUIDs.
create table public.studio_drafts (
    id text primary key,
    owner_user_id uuid not null references auth.users(id) on delete restrict,
    title text null,
    payload jsonb not null,
    asset_url text null,
    media_asset_id uuid null references public.studio_media_assets(id) on delete restrict,
    payload_fingerprint text not null,
    status text not null default 'draft'
        check (status in ('draft', 'archived')),
    archived_at timestamptz null,
    created_at timestamptz not null default pg_catalog.now(),
    updated_at timestamptz not null default pg_catalog.now(),
    constraint studio_drafts_id_valid
        check (pg_catalog.btrim(id) <> '' and pg_catalog.length(id) <= 128),
    constraint studio_drafts_payload_object
        check (pg_catalog.jsonb_typeof(payload) = 'object'),
    constraint studio_drafts_fingerprint_valid
        check (payload_fingerprint ~ '^[0-9a-f]{64}$'),
    constraint studio_drafts_asset_url_https
        check (asset_url is null or asset_url = '' or asset_url ~ '^https://'),
    constraint studio_drafts_asset_id_consistent
        check (
            coalesce(payload #>> '{media,asset_id}', '') =
            coalesce(media_asset_id::text, '')
        ),
    constraint studio_drafts_archive_consistent
        check ((status = 'archived') = (archived_at is not null))
);

create index studio_drafts_owner_updated_idx
    on public.studio_drafts(owner_user_id, updated_at desc);
create index studio_drafts_media_asset_id_idx
    on public.studio_drafts(media_asset_id)
    where media_asset_id is not null;

-- One durable approval record per draft revision. A separate row preserves
-- the history of approvals when the draft changes.
create table public.studio_approvals (
    id uuid primary key default pg_catalog.gen_random_uuid(),
    owner_user_id uuid not null references auth.users(id) on delete restrict,
    draft_id text not null references public.studio_drafts(id) on delete restrict,
    payload_fingerprint text not null,
    preflight_idempotency_key text not null,
    idempotency_key text not null,
    preflight_checked_at timestamptz not null,
    scheduled_for timestamptz not null,
    target_platforms text[] not null,
    status text not null default 'pending'
        check (status in ('pending', 'approved', 'rejected', 'cancelled', 'superseded', 'completed', 'dry_run_completed')),
    decision_note text null,
    created_at timestamptz not null default pg_catalog.now(),
    approved_at timestamptz null,
    completed_at timestamptz null,
    constraint studio_approvals_fingerprint_valid
        check (payload_fingerprint ~ '^[0-9a-f]{64}$'),
    constraint studio_approvals_preflight_idempotency_valid
        check (preflight_idempotency_key ~ '^[0-9a-f]{64}$'),
    constraint studio_approvals_idempotency_valid
        check (pg_catalog.length(idempotency_key) between 16 and 128),
    constraint studio_approvals_targets_valid
        check (
            pg_catalog.cardinality(target_platforms) between 1 and 3
            and target_platforms <@ array['youtube', 'facebook', 'instagram']::text[]
        ),
    constraint studio_approvals_decision_consistent
        check (
            (status not in ('approved', 'completed', 'dry_run_completed') or approved_at is not null)
            and (status not in ('rejected', 'cancelled', 'superseded', 'completed', 'dry_run_completed') or completed_at is not null)
        ),
    constraint studio_approvals_owner_idempotency_unique
        unique (owner_user_id, idempotency_key)
);

-- A draft may have at most one active approval, regardless of fingerprint.
-- The repository supersedes an older active approval in the same transaction
-- before inserting a new one.
create unique index studio_approvals_one_active_per_draft_uidx
    on public.studio_approvals(owner_user_id, draft_id)
    where status in ('pending', 'approved');
create index studio_approvals_owner_status_idx
    on public.studio_approvals(owner_user_id, status, created_at desc);
create index studio_approvals_draft_created_idx
    on public.studio_approvals(draft_id, created_at desc);

-- Append-only audit trail. References are intentionally stored as values,
-- not foreign keys, so audit history is not rewritten by parent deletion.
create table public.studio_workflow_events (
    id uuid primary key default pg_catalog.gen_random_uuid(),
    owner_user_id uuid not null,
    draft_id text null,
    approval_id uuid null,
    job_id uuid null,
    request_id bigint null,
    event_type text not null,
    metadata jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default pg_catalog.now(),
    constraint studio_workflow_events_type_valid
        check (pg_catalog.btrim(event_type) <> '' and pg_catalog.length(event_type) <= 80),
    constraint studio_workflow_events_metadata_object
        check (pg_catalog.jsonb_typeof(metadata) = 'object')
);

create index studio_workflow_events_owner_created_idx
    on public.studio_workflow_events(owner_user_id, created_at desc);
create index studio_workflow_events_draft_created_idx
    on public.studio_workflow_events(draft_id, created_at desc)
    where draft_id is not null;
create index studio_workflow_events_approval_created_idx
    on public.studio_workflow_events(approval_id, created_at desc)
    where approval_id is not null;
create index studio_workflow_events_job_created_idx
    on public.studio_workflow_events(job_id, created_at desc)
    where job_id is not null;

-- Atomic draft save: a changed payload supersedes active approvals in the
-- same transaction, and archived drafts are restored only by an explicit save.
create or replace function public.save_studio_draft(
    p_owner_user_id uuid,
    p_id text,
    p_title text,
    p_payload jsonb,
    p_asset_url text,
    p_media_asset_id uuid,
    p_payload_fingerprint text
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_existing_owner uuid;
    v_old_fingerprint text;
    v_saved public.studio_drafts%rowtype;
    v_superseded_count integer := 0;
    v_cancelled_jobs_count integer := 0;
begin
    if p_id is null or pg_catalog.btrim(p_id) = '' or pg_catalog.length(p_id) > 128 then
        raise exception 'Invalid draft id.';
    end if;
    if p_payload is null or pg_catalog.jsonb_typeof(p_payload) <> 'object' then
        raise exception 'Draft payload must be a JSON object.';
    end if;
    if p_payload_fingerprint is null or p_payload_fingerprint !~ '^[0-9a-f]{64}$' then
        raise exception 'Invalid server payload fingerprint.';
    end if;
    if p_asset_url is not null and p_asset_url <> '' and p_asset_url !~ '^https://' then
        raise exception 'Draft media URL must use HTTPS.';
    end if;
    if coalesce(p_payload #>> '{media,asset_id}', '') <> coalesce(p_media_asset_id::text, '') then
        raise exception 'Draft media asset reference mismatch.';
    end if;

    select owner_user_id, payload_fingerprint
      into v_existing_owner, v_old_fingerprint
      from public.studio_drafts
     where id = p_id
     for update;

    if found and v_existing_owner <> p_owner_user_id then
        raise exception 'Draft id is already owned by another account.';
    end if;

    if found and v_old_fingerprint <> p_payload_fingerprint then
        update public.studio_approvals
           set status = 'superseded',
               completed_at = pg_catalog.now()
         where owner_user_id = p_owner_user_id
           and draft_id = p_id
           and status in ('pending', 'approved');
        get diagnostics v_superseded_count = row_count;

         update public.studio_publish_jobs
            set status = 'cancelled',
                error_code = 'draft_revision_changed',
                locked_until = null,
                updated_at = pg_catalog.now()
          where owner_user_id = p_owner_user_id
            and draft_id = p_id
            and status in ('queued', 'preparing', 'failed_retryable');
         get diagnostics v_cancelled_jobs_count = row_count;
     end if;

     insert into public.studio_drafts as current_draft (
        id, owner_user_id, title, payload, asset_url, media_asset_id,
        payload_fingerprint, status, archived_at, updated_at
    )
    values (
        p_id, p_owner_user_id, p_title, p_payload, nullif(p_asset_url, ''),
        p_media_asset_id, p_payload_fingerprint, 'draft', null, pg_catalog.now()
    )
    on conflict (id) do update
       set title = excluded.title,
           payload = excluded.payload,
           asset_url = excluded.asset_url,
           media_asset_id = excluded.media_asset_id,
           payload_fingerprint = excluded.payload_fingerprint,
           status = 'draft',
           archived_at = null,
           updated_at = pg_catalog.now()
     where current_draft.owner_user_id = excluded.owner_user_id
    returning * into v_saved;

    if not found then
        raise exception 'Draft could not be saved for this owner.';
    end if;

    insert into public.studio_workflow_events (
        owner_user_id, draft_id, event_type, metadata
    )
    values (
        p_owner_user_id,
        p_id,
        'draft_saved',
        pg_catalog.jsonb_build_object(
            'payload_fingerprint', p_payload_fingerprint,
            'superseded_approvals', v_superseded_count,
            'cancelled_jobs', v_cancelled_jobs_count
        )
    );

    return pg_catalog.jsonb_build_object(
        'id', v_saved.id,
        'title', v_saved.title,
        'payload', v_saved.payload,
        'asset_url', v_saved.asset_url,
        'media_asset_id', v_saved.media_asset_id,
        'payload_fingerprint', v_saved.payload_fingerprint,
        'status', v_saved.status,
        'created_at', v_saved.created_at,
        'updated_at', v_saved.updated_at
    );
end;
$function$;

create or replace function public.archive_studio_draft(
    p_owner_user_id uuid,
    p_draft_id text
)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_updated_id text;
    v_cancelled_count integer := 0;
begin
    update public.studio_drafts
       set status = 'archived',
           archived_at = pg_catalog.now(),
           updated_at = pg_catalog.now()
     where id = p_draft_id
       and owner_user_id = p_owner_user_id
       and status <> 'archived'
    returning id into v_updated_id;

    if not found then
        return false;
    end if;

    update public.studio_approvals
       set status = 'cancelled',
           completed_at = pg_catalog.now()
     where owner_user_id = p_owner_user_id
       and draft_id = p_draft_id
       and status in ('pending', 'approved');
    get diagnostics v_cancelled_count = row_count;

    update public.studio_publish_jobs
        set status = 'cancelled',
            error_code = 'draft_archived',
            locked_until = null,
            updated_at = pg_catalog.now()
      where owner_user_id = p_owner_user_id
        and draft_id = p_draft_id
        and status in ('queued', 'preparing', 'failed_retryable');

    insert into public.studio_workflow_events (
        owner_user_id, draft_id, event_type, metadata
    )
    values (
        p_owner_user_id,
        p_draft_id,
        'draft_archived',
        pg_catalog.jsonb_build_object('cancelled_approvals', v_cancelled_count)
    );
    return true;
end;
$function$;

create or replace function public.create_studio_approval(
    p_owner_user_id uuid,
    p_draft_id text,
    p_payload_fingerprint text,
    p_preflight_idempotency_key text,
    p_idempotency_key text,
    p_preflight_checked_at timestamptz,
    p_scheduled_for timestamptz,
    p_target_platforms text[]
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_draft public.studio_drafts%rowtype;
    v_existing public.studio_approvals%rowtype;
    v_approval public.studio_approvals%rowtype;
    v_superseded_count integer := 0;
    v_cancelled_jobs_count integer := 0;
begin
    if p_payload_fingerprint is null or p_payload_fingerprint !~ '^[0-9a-f]{64}$' then
        raise exception 'Invalid server payload fingerprint.';
    end if;
    if p_preflight_idempotency_key is null or p_preflight_idempotency_key !~ '^[0-9a-f]{64}$' then
        raise exception 'Invalid preflight idempotency key.';
    end if;
    if p_idempotency_key is null or pg_catalog.length(p_idempotency_key) not between 16 and 128 then
        raise exception 'Invalid approval idempotency key.';
    end if;
    if p_preflight_checked_at is null or p_preflight_checked_at < pg_catalog.now() - interval '15 minutes'
       or p_preflight_checked_at > pg_catalog.now() + interval '1 minute' then
        raise exception 'Preflight result is missing or expired.';
    end if;
    if p_scheduled_for is null or p_scheduled_for <= pg_catalog.now() then
        raise exception 'Approval schedule must be in the future.';
    end if;
    if p_target_platforms is null or pg_catalog.cardinality(p_target_platforms) not between 1 and 3
       or not (p_target_platforms <@ array['youtube', 'facebook', 'instagram']::text[]) then
        raise exception 'Invalid approval target platforms.';
    end if;

    select *
      into v_existing
      from public.studio_approvals
     where owner_user_id = p_owner_user_id
       and idempotency_key = p_idempotency_key;
    if found then
        if v_existing.draft_id <> p_draft_id
           or v_existing.payload_fingerprint <> p_payload_fingerprint then
            raise exception 'Approval idempotency key was reused for a different draft revision.';
        end if;
        return pg_catalog.jsonb_build_object(
            'id', v_existing.id,
            'status', v_existing.status,
            'idempotent_replay', true
        );
    end if;

    select *
      into v_draft
      from public.studio_drafts
     where id = p_draft_id
       and owner_user_id = p_owner_user_id
       and status = 'draft'
     for update;

    if not found or v_draft.payload_fingerprint <> p_payload_fingerprint then
        raise exception 'Draft revision changed; save and preflight again.';
    end if;
    if v_draft.payload -> 'target_platforms' is distinct from pg_catalog.to_jsonb(p_target_platforms) then
        raise exception 'Approval targets do not match the saved draft.';
    end if;
    if nullif(v_draft.payload #>> '{scheduled_for}', '')::timestamptz is distinct from p_scheduled_for then
        raise exception 'Approval schedule does not match the saved draft.';
    end if;

    -- Recheck after locking the draft: a concurrent request may have inserted
    -- this idempotency key while the current transaction waited for the draft.
    select *
      into v_existing
      from public.studio_approvals
     where owner_user_id = p_owner_user_id
       and idempotency_key = p_idempotency_key
      for update;

    if found then
        if v_existing.draft_id <> p_draft_id
           or v_existing.payload_fingerprint <> p_payload_fingerprint then
            raise exception 'Approval idempotency key was reused for a different draft revision.';
        end if;
        return pg_catalog.jsonb_build_object(
            'id', v_existing.id,
            'status', v_existing.status,
            'idempotent_replay', true
        );
    end if;

    select *
      into v_existing
      from public.studio_approvals
     where owner_user_id = p_owner_user_id
       and draft_id = p_draft_id
       and status in ('pending', 'approved')
      for update;

    if found then
        if v_existing.payload_fingerprint = p_payload_fingerprint
           and v_existing.idempotency_key = p_idempotency_key then
            return pg_catalog.jsonb_build_object(
                'id', v_existing.id,
                'status', v_existing.status,
                'idempotent_replay', true
            );
        end if;

        update public.studio_approvals
           set status = 'superseded',
               completed_at = pg_catalog.now()
         where id = v_existing.id
           and owner_user_id = p_owner_user_id;
        update public.studio_publish_jobs
           set status = 'cancelled',
               error_code = 'approval_superseded',
               locked_until = null,
               completed_at = pg_catalog.now(),
               updated_at = pg_catalog.now()
         where owner_user_id = p_owner_user_id
           and approval_id = v_existing.id
           and status in ('queued', 'preparing', 'failed_retryable');
        get diagnostics v_cancelled_jobs_count = row_count;
        v_superseded_count := 1;
    end if;

    insert into public.studio_approvals (
        owner_user_id, draft_id, payload_fingerprint, preflight_idempotency_key, idempotency_key,
        preflight_checked_at, scheduled_for, target_platforms, status
    )
    values (
        p_owner_user_id, p_draft_id, p_payload_fingerprint, p_preflight_idempotency_key, p_idempotency_key,
        p_preflight_checked_at, p_scheduled_for, p_target_platforms, 'pending'
    )
    on conflict (owner_user_id, idempotency_key) do nothing
    returning * into v_approval;

    if not found then
        select *
          into v_existing
          from public.studio_approvals
         where owner_user_id = p_owner_user_id
           and idempotency_key = p_idempotency_key
         for update;
        if not found
           or v_existing.draft_id <> p_draft_id
           or v_existing.payload_fingerprint <> p_payload_fingerprint then
            raise exception 'Approval idempotency conflict could not be reconciled.';
        end if;
        return pg_catalog.jsonb_build_object(
            'id', v_existing.id,
            'status', v_existing.status,
            'idempotent_replay', true
        );
    end if;

    insert into public.studio_workflow_events (
        owner_user_id, draft_id, approval_id, event_type, metadata
    )
    values (
        p_owner_user_id,
        p_draft_id,
        v_approval.id,
        'approval_requested',
        pg_catalog.jsonb_build_object(
            'payload_fingerprint', p_payload_fingerprint,
            'target_platforms', p_target_platforms,
            'superseded_approvals', v_superseded_count,
            'cancelled_publish_jobs', v_cancelled_jobs_count
        )
    );

    return pg_catalog.jsonb_build_object(
        'id', v_approval.id,
        'status', v_approval.status,
        'idempotent_replay', false
    );
end;
$function$;

create or replace function public.complete_studio_dry_run(
    p_owner_user_id uuid,
    p_approval_id uuid,
    p_simulation_id text
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_approval public.studio_approvals%rowtype;
    v_draft public.studio_drafts%rowtype;
    v_draft_found boolean := false;
    v_cancelled_jobs_count integer := 0;
begin
    select * into v_approval
      from public.studio_approvals
     where id = p_approval_id
       and owner_user_id = p_owner_user_id;
    if not found or v_approval.status <> 'approved' then
        raise exception 'Only an approved request can complete a dry run.';
    end if;

    -- Global lock order: draft first, then approval.
    select * into v_draft
      from public.studio_drafts
     where id = v_approval.draft_id
       and owner_user_id = p_owner_user_id
       and status = 'draft'
     for update;
    v_draft_found := found;

    select * into v_approval
      from public.studio_approvals
     where id = p_approval_id
       and owner_user_id = p_owner_user_id
     for update;
    if not found or v_approval.status <> 'approved' then
        raise exception 'Approval changed before dry-run completion.';
    end if;

    if not v_draft_found or v_draft.payload_fingerprint <> v_approval.payload_fingerprint then
        update public.studio_approvals
           set status = 'superseded', completed_at = pg_catalog.now()
         where id = p_approval_id
           and owner_user_id = p_owner_user_id;
        insert into public.studio_workflow_events (
            owner_user_id, draft_id, approval_id, event_type, metadata
        )
        values (
            p_owner_user_id, v_approval.draft_id, p_approval_id,
            'approval_superseded',
            pg_catalog.jsonb_build_object('reason', 'draft_changed_before_dry_run_completion')
        );
        return pg_catalog.jsonb_build_object('id', p_approval_id, 'status', 'superseded');
    end if;

    -- Lock child jobs only after draft and approval to preserve the global
    -- draft -> approval -> job lock order.
    perform job.id
      from public.studio_publish_jobs as job
     where job.owner_user_id = p_owner_user_id
       and job.approval_id = p_approval_id
     order by job.id
     for update;

    if exists (
        select 1
          from public.studio_publish_jobs as job
         where job.owner_user_id = p_owner_user_id
           and job.approval_id = p_approval_id
           and job.status in ('publishing', 'uncertain')
    ) then
        raise exception 'A publish job is already running or uncertain; manual dry-run cannot complete it.';
    end if;

    update public.studio_publish_jobs
       set status = 'cancelled',
           error_code = 'completed_via_manual_dry_run',
           locked_until = null,
           completed_at = pg_catalog.now(),
           updated_at = pg_catalog.now()
     where owner_user_id = p_owner_user_id
       and approval_id = p_approval_id
       and status in ('queued', 'preparing', 'failed_retryable');
    get diagnostics v_cancelled_jobs_count = row_count;

    update public.studio_approvals
       set status = 'dry_run_completed',
           completed_at = pg_catalog.now()
     where id = p_approval_id
       and owner_user_id = p_owner_user_id
       and status = 'approved';

    if v_cancelled_jobs_count > 0 then
        insert into public.studio_workflow_events (
            owner_user_id, draft_id, approval_id, event_type, metadata
        )
        values (
            p_owner_user_id,
            v_approval.draft_id,
            p_approval_id,
            'publish_jobs_cancelled',
            pg_catalog.jsonb_build_object(
                'reason', 'completed_via_manual_dry_run',
                'cancelled_count', v_cancelled_jobs_count
            )
        );
    end if;

    insert into public.studio_workflow_events (
        owner_user_id, draft_id, approval_id, event_type, metadata
    )
    values (
        p_owner_user_id,
        v_approval.draft_id,
        p_approval_id,
        'dry_run_completed',
        pg_catalog.jsonb_build_object(
            'simulation_id', pg_catalog.left(p_simulation_id, 120),
            'cancelled_publish_jobs', v_cancelled_jobs_count
        )
    );

    return pg_catalog.jsonb_build_object(
        'id', p_approval_id,
        'status', 'dry_run_completed',
        'completed_at', pg_catalog.now()
    );
end;
$function$;

create or replace function public.decide_studio_approval(
    p_owner_user_id uuid,
    p_approval_id uuid,
    p_decision text,
    p_preflight_checked_at timestamptz default null,
    p_decision_note text default null
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_approval public.studio_approvals%rowtype;
    v_draft public.studio_drafts%rowtype;
    v_draft_id text;
    v_draft_found boolean := false;
    v_new_status text;
    v_platform text;
    v_target_key text;
    v_job_id uuid;
    v_job_payload jsonb;
    v_publish_jobs_count integer := 0;
    v_cancelled_jobs_count integer := 0;
begin
    if p_decision not in ('approved', 'rejected') then
        raise exception 'Decision must be approved or rejected.';
    end if;
    if p_decision = 'approved' and (
        p_preflight_checked_at is null
        or p_preflight_checked_at < pg_catalog.now() - interval '15 minutes'
        or p_preflight_checked_at > pg_catalog.now() + interval '1 minute'
    ) then
        raise exception 'A fresh server-side preflight is required.';
    end if;

    select draft_id
      into v_draft_id
      from public.studio_approvals
     where id = p_approval_id
       and owner_user_id = p_owner_user_id;
    if not found then
        raise exception 'Approval does not exist for this owner.';
    end if;

    -- Global lock order: draft first, then approval.
    select * into v_draft
      from public.studio_drafts
     where id = v_draft_id
       and owner_user_id = p_owner_user_id
       and status = 'draft'
     for update;
    v_draft_found := found;

    select * into v_approval
      from public.studio_approvals
     where id = p_approval_id
       and owner_user_id = p_owner_user_id
     for update;
    if not found or v_approval.status <> 'pending' or v_approval.draft_id <> v_draft_id then
        raise exception 'Approval is not pending.';
    end if;

    if p_decision = 'approved' and 'youtube' = any(v_approval.target_platforms) then
        raise exception 'YouTube approvals are outside the current Facebook/Instagram publishing phase.';
    end if;

    if not v_draft_found
       or v_draft.payload_fingerprint <> v_approval.payload_fingerprint
       or (p_decision = 'approved' and v_approval.scheduled_for <= pg_catalog.now()) then
        update public.studio_approvals
           set status = 'superseded',
               completed_at = pg_catalog.now()
         where id = p_approval_id
           and owner_user_id = p_owner_user_id;
                 update public.studio_publish_jobs
            set status = 'cancelled',
                error_code = 'approval_superseded',
                locked_until = null,
                completed_at = pg_catalog.now(),
                updated_at = pg_catalog.now()
          where owner_user_id = p_owner_user_id
            and approval_id = p_approval_id
            and status in ('queued', 'preparing', 'failed_retryable');
insert into public.studio_workflow_events (
            owner_user_id, draft_id, approval_id, event_type, metadata
        )
        values (
            p_owner_user_id, v_approval.draft_id, p_approval_id,
            'approval_superseded',
            pg_catalog.jsonb_build_object('reason', 'draft_changed_or_schedule_expired')
        );
        return pg_catalog.jsonb_build_object('status', 'superseded');
    end if;

    v_new_status := p_decision;
    update public.studio_approvals
       set status = v_new_status,
           preflight_checked_at = case when v_new_status = 'approved' then p_preflight_checked_at else preflight_checked_at end,
           decision_note = pg_catalog.left(p_decision_note, 500),
           approved_at = case when v_new_status = 'approved' then pg_catalog.now() else null end,
           completed_at = case when v_new_status = 'rejected' then pg_catalog.now() else null end
     where id = p_approval_id
       and owner_user_id = p_owner_user_id
       and status = 'pending';

    if v_new_status = 'approved' then
        for v_platform in
            select distinct selected.platform
              from pg_catalog.unnest(v_approval.target_platforms) as selected(platform)
             where selected.platform in ('facebook', 'instagram')
             order by selected.platform
        loop
            v_target_key := case
                when v_platform = 'facebook' then 'facebook_news_publish'
                else 'instagram_reels_publish'
            end;
            v_job_payload := pg_catalog.jsonb_build_object(
                'schema_version', 1,
                'snapshot_source', 'studio_approval',
                'approval_id', v_approval.id,
                'draft_id', v_approval.draft_id,
                'target_key', v_target_key,
                'platform', v_platform,
                'execution_mode', 'dry_run',
                'payload_fingerprint', v_approval.payload_fingerprint,
                'preflight_idempotency_key', v_approval.preflight_idempotency_key,
                'scheduled_for', v_approval.scheduled_for,
                'media_asset_id', v_draft.media_asset_id,
                'draft_snapshot', v_draft.payload
            );

            v_job_id := null;
            insert into public.studio_publish_jobs (
                group_id, owner_user_id, platform, idempotency_key, payload,
                media_asset_id, status, scheduled_for, target_key, execution_mode,
                fencing_token, draft_id, approval_id, payload_fingerprint
            )
            values (
                v_approval.id,
                p_owner_user_id,
                v_platform,
                pg_catalog.md5('studio-approval-publish|' || v_approval.id::text || '|' || v_platform),
                v_job_payload,
                v_draft.media_asset_id,
                'queued',
                v_approval.scheduled_for,
                v_target_key,
                'dry_run',
                0,
                v_approval.draft_id,
                v_approval.id,
                v_approval.payload_fingerprint
            )
            on conflict (owner_user_id, idempotency_key, platform) do nothing
            returning id into v_job_id;

            if v_job_id is null then
                select job.id
                  into v_job_id
                  from public.studio_publish_jobs as job
                 where job.owner_user_id = p_owner_user_id
                   and job.idempotency_key = pg_catalog.md5(
                       'studio-approval-publish|' || v_approval.id::text || '|' || v_platform
                   )
                   and job.platform = v_platform
                   and job.approval_id = v_approval.id
                   and job.draft_id = v_approval.draft_id
                   and job.payload_fingerprint = v_approval.payload_fingerprint
                   and job.target_key = v_target_key
                   and job.execution_mode = 'dry_run'
                   and job.scheduled_for = v_approval.scheduled_for
                   and job.media_asset_id is not distinct from v_draft.media_asset_id
                   and job.payload = v_job_payload;
                if not found then
                    raise exception 'Approval publish job idempotency conflict could not be reconciled.';
                end if;
            end if;

            v_publish_jobs_count := v_publish_jobs_count + 1;
            insert into public.studio_workflow_events (
                owner_user_id, draft_id, approval_id, job_id, event_type, metadata
            )
            values (
                p_owner_user_id, v_approval.draft_id, v_approval.id, v_job_id,
                'publish_job_queued_for_approval',
                pg_catalog.jsonb_build_object(
                    'platform', v_platform,
                    'target_key', v_target_key,
                    'payload_fingerprint', v_approval.payload_fingerprint
                )
            );
        end loop;
    else
        update public.studio_publish_jobs
           set status = 'cancelled',
               error_code = 'approval_rejected',
               locked_until = null,
               completed_at = pg_catalog.now(),
               updated_at = pg_catalog.now()
         where owner_user_id = p_owner_user_id
           and approval_id = p_approval_id
           and status in ('queued', 'preparing', 'failed_retryable');
        get diagnostics v_cancelled_jobs_count = row_count;
    end if;

    insert into public.studio_workflow_events (
        owner_user_id, draft_id, approval_id, event_type, metadata
    )
    values (
        p_owner_user_id,
        v_approval.draft_id,
        p_approval_id,
        'approval_' || v_new_status,
        pg_catalog.jsonb_build_object(
            'decision_note_present', p_decision_note is not null,
            'publish_jobs_created', v_publish_jobs_count,
            'cancelled_publish_jobs', v_cancelled_jobs_count
        )
    );

    return pg_catalog.jsonb_build_object(
        'status', v_new_status,
        'preflight_checked_at', p_preflight_checked_at,
        'publish_jobs_created', v_publish_jobs_count,
        'cancelled_publish_jobs', v_cancelled_jobs_count
    );
end;
$function$;

-- One row per automation target. Jobs remain disabled and DRY_RUN by default.
create table public.studio_automation_schedules (
    id uuid primary key default pg_catalog.gen_random_uuid(),
    owner_user_id uuid not null references auth.users(id) on delete restrict,
    target_key text not null
        check (target_key in ('facebook_news_generate', 'facebook_news_publish', 'instagram_reels_generate', 'instagram_reels_publish')),
    enabled boolean not null default false,
    execution_mode text not null default 'dry_run'
        check (execution_mode in ('dry_run', 'live')),
    require_approval boolean not null default true,
    timezone text not null default 'Asia/Amman',
    schedule_slots jsonb not null default '[]'::jsonb
        check (pg_catalog.jsonb_typeof(schedule_slots) = 'array'),
    next_run_at timestamptz null,
    last_run_at timestamptz null,
    last_run_status text null,
    last_error_code text null,
    last_job_id uuid null,
    created_at timestamptz not null default pg_catalog.now(),
    updated_at timestamptz not null default pg_catalog.now(),
    constraint studio_automation_schedules_owner_target_unique
        unique (owner_user_id, target_key),
    constraint studio_automation_schedules_timezone_valid
        check (pg_catalog.btrim(timezone) <> '' and pg_catalog.length(timezone) <= 64)
);

create index studio_automation_schedules_enabled_idx
    on public.studio_automation_schedules(enabled, target_key);

-- Extend the existing empty queue without replacing its existing idempotency
-- index or legacy locked_until lease field.
alter table public.studio_publish_jobs
    drop constraint studio_publish_jobs_status_check;
alter table public.studio_publish_jobs
    add constraint studio_publish_jobs_status_check
    check (status in ('queued', 'preparing', 'publishing', 'succeeded', 'completed', 'dry_run_completed', 'skipped_waiting_approval', 'cancelled', 'failed_retryable', 'failed_permanent', 'uncertain'));

alter table public.studio_publish_jobs
    add column scheduled_for timestamptz null,
    add column draft_id text null,
    add column approval_id uuid null,
    add column target_key text null,
    add column execution_mode text not null default 'dry_run',
    add column fencing_token bigint not null default 0,
    add column max_attempts integer not null default 3,
    add column payload_fingerprint text null;

alter table public.studio_publish_jobs
    add constraint studio_publish_jobs_draft_id_fkey
        foreign key (draft_id) references public.studio_drafts(id) on delete set null,
    add constraint studio_publish_jobs_approval_id_fkey
        foreign key (approval_id) references public.studio_approvals(id) on delete set null,
    add constraint studio_publish_jobs_target_key_valid
        check (target_key is null or target_key in ('facebook_news_generate', 'facebook_news_publish', 'instagram_reels_generate', 'instagram_reels_publish')),
    add constraint studio_publish_jobs_execution_mode_valid
        check (execution_mode in ('dry_run', 'live')),
    add constraint studio_publish_jobs_fencing_token_nonnegative
        check (fencing_token >= 0),
    add constraint studio_publish_jobs_max_attempts_valid
        check (max_attempts between 1 and 10),
    add constraint studio_publish_jobs_payload_fingerprint_valid
        check (payload_fingerprint is null or payload_fingerprint ~ '^[0-9a-f]{64}$'),
    add constraint studio_publish_jobs_approval_binding_required
        check (
            target_key is null
            or target_key not in ('facebook_news_publish', 'instagram_reels_publish')
            or (
                platform in ('facebook', 'instagram')
                and draft_id is not null
                and approval_id is not null
                and scheduled_for is not null
                and payload_fingerprint is not null
                and payload_fingerprint ~ '^[0-9a-f]{64}$'
                and coalesce(payload ->> 'schema_version', '') = '1'
                and coalesce(payload ->> 'snapshot_source', '') = 'studio_approval'
                and coalesce(payload ->> 'approval_id', '') = approval_id::text
                and coalesce(payload ->> 'draft_id', '') = draft_id
                and coalesce(payload ->> 'target_key', '') = target_key
                and coalesce(payload ->> 'platform', '') = platform
                and coalesce(payload ->> 'execution_mode', '') = 'dry_run'
                and coalesce(payload ->> 'payload_fingerprint', '') = payload_fingerprint
                and coalesce(payload ->> 'preflight_idempotency_key', '') ~ '^[0-9a-f]{64}$'
                and coalesce(payload ->> 'media_asset_id', '') = coalesce(media_asset_id::text, '')
                and coalesce((payload ->> 'scheduled_for')::timestamptz = scheduled_for, false)
                and coalesce(
                    target_key = case
                        when platform = 'facebook' then 'facebook_news_publish'
                        when platform = 'instagram' then 'instagram_reels_publish'
                        else null
                    end,
                    false
                )
                and coalesce(pg_catalog.jsonb_typeof(payload -> 'draft_snapshot') = 'object', false)
            )
        );

create index studio_publish_jobs_scheduled_queue_idx
    on public.studio_publish_jobs(status, scheduled_for)
    where status in ('queued', 'failed_retryable') and scheduled_for is not null;
create index studio_publish_jobs_draft_id_idx
    on public.studio_publish_jobs(draft_id)
    where draft_id is not null;
create index studio_publish_jobs_approval_id_idx
    on public.studio_publish_jobs(approval_id)
    where approval_id is not null;
create index studio_publish_jobs_media_asset_id_idx
    on public.studio_publish_jobs(media_asset_id)
    where media_asset_id is not null;

-- No browser access. The backend uses its server-side service_role client and
-- always applies explicit owner_user_id filters.
alter table public.studio_drafts enable row level security;
alter table public.studio_approvals enable row level security;
alter table public.studio_workflow_events enable row level security;
alter table public.studio_automation_schedules enable row level security;

revoke all on table public.studio_drafts from anon, authenticated;
revoke all on table public.studio_approvals from anon, authenticated;
revoke all on table public.studio_workflow_events from anon, authenticated;
revoke all on table public.studio_automation_schedules from anon, authenticated;

revoke all on table public.studio_drafts from service_role;
grant select on table public.studio_drafts to service_role;
revoke all on table public.studio_approvals from service_role;
grant select on table public.studio_approvals to service_role;
revoke all on table public.studio_workflow_events from service_role;
grant select on table public.studio_workflow_events to service_role;
revoke all on table public.studio_automation_schedules from service_role;
grant select on table public.studio_automation_schedules to service_role;

-- Keep the event log append-only for the application role.
revoke update, delete, truncate, references, trigger on table public.studio_workflow_events
    from public, anon, authenticated, service_role;

-- SECURITY DEFINER functions are owned by postgres (the migration owner) and
-- use only schema-qualified references with a locked search_path.
create or replace function public.save_studio_automation_schedule(
    p_owner_user_id uuid,
    p_target_key text,
    p_enabled boolean,
    p_execution_mode text,
    p_require_approval boolean,
    p_timezone text,
    p_schedule_slots jsonb,
    p_next_run_at timestamptz
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_schedule public.studio_automation_schedules%rowtype;
    v_slot jsonb;
    v_weekday jsonb;
    v_weekdays jsonb;
begin
    if p_target_key not in ('facebook_news_generate', 'facebook_news_publish', 'instagram_reels_generate', 'instagram_reels_publish') then
        raise exception 'Unsupported automation target.';
    end if;
    if p_execution_mode <> 'dry_run' then
        raise exception 'Only DRY_RUN schedules are allowed before owner-approved cutover.';
    end if;
    if p_require_approval is not true then
        raise exception 'Owner approval is mandatory for every publication in this phase.';
    end if;
    if p_timezone <> 'Asia/Amman' then
        raise exception 'Schedules must use the Asia/Amman timezone.';
    end if;
    if p_schedule_slots is null or pg_catalog.jsonb_typeof(p_schedule_slots) is distinct from 'array' then
        raise exception 'Schedule slots must be a JSON array.';
    end if;
    if p_enabled and pg_catalog.jsonb_array_length(p_schedule_slots) = 0 then
        raise exception 'An enabled schedule must include at least one slot.';
    end if;
    if pg_catalog.jsonb_array_length(p_schedule_slots) > 32 then
        raise exception 'Too many schedule slots.';
    end if;

    for v_slot in select value from pg_catalog.jsonb_array_elements(p_schedule_slots)
    loop
        if pg_catalog.jsonb_typeof(v_slot) is distinct from 'object'
           or coalesce(v_slot ->> 'local_time', '') !~ '^(?:[01][0-9]|2[0-3]):[0-5][0-9]$'
           or pg_catalog.jsonb_typeof(v_slot -> 'weekdays') is distinct from 'array' then
            raise exception 'Invalid schedule slot structure.';
        end if;
        v_weekdays := v_slot -> 'weekdays';
        if pg_catalog.jsonb_array_length(v_weekdays) < 1
           or pg_catalog.jsonb_array_length(v_weekdays) > 7 then
            raise exception 'Each schedule slot requires one to seven weekdays.';
        end if;
        for v_weekday in select value from pg_catalog.jsonb_array_elements(v_weekdays)
        loop
            if pg_catalog.jsonb_typeof(v_weekday) is distinct from 'number'
               or (v_weekday #>> '{}') !~ '^[0-6]$' then
                raise exception 'Weekdays must be integers from 0 through 6.';
            end if;
        end loop;
    end loop;

    if p_enabled and p_next_run_at is null then
        raise exception 'An enabled schedule must include its next run time.';
    end if;

    insert into public.studio_automation_schedules (
        owner_user_id, target_key, enabled, execution_mode, require_approval,
        timezone, schedule_slots, next_run_at
    )
    values (
        p_owner_user_id, p_target_key, p_enabled, 'dry_run', p_require_approval,
        'Asia/Amman', p_schedule_slots, p_next_run_at
    )
    on conflict (owner_user_id, target_key)
    do update set
        enabled = excluded.enabled,
        execution_mode = excluded.execution_mode,
        require_approval = excluded.require_approval,
        timezone = excluded.timezone,
        schedule_slots = excluded.schedule_slots,
        next_run_at = excluded.next_run_at,
        updated_at = pg_catalog.now()
    returning * into v_schedule;

    insert into public.studio_workflow_events (owner_user_id, event_type, metadata)
    values (
        p_owner_user_id,
        'automation_schedule_saved',
        pg_catalog.jsonb_build_object(
            'target_key', p_target_key,
            'enabled', p_enabled,
            'execution_mode', 'dry_run',
            'require_approval', p_require_approval,
            'timezone', 'Asia/Amman',
            'slot_count', pg_catalog.jsonb_array_length(p_schedule_slots)
        )
    );

    return pg_catalog.jsonb_build_object(
        'schedule_id', v_schedule.id,
        'target_key', v_schedule.target_key,
        'enabled', v_schedule.enabled,
        'execution_mode', v_schedule.execution_mode,
        'require_approval', v_schedule.require_approval,
        'timezone', v_schedule.timezone,
        'schedule_slots', v_schedule.schedule_slots,
        'next_run_at', v_schedule.next_run_at
    );
end;
$function$;

create or replace function public.enqueue_scheduled_studio_job(
    p_schedule_id uuid,
    p_run_date date,
    p_local_time text,
    p_scheduled_for timestamptz
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_schedule public.studio_automation_schedules%rowtype;
    v_platform text;
    v_weekday integer;
    v_expected timestamptz;
    v_slot_key text;
    v_idempotency_key text;
    v_job_id uuid;
    v_inserted boolean := false;
    v_rows integer;
    v_job_ids jsonb := '[]'::jsonb;
    v_job_count integer := 0;
    v_first_job_id uuid;
    v_publish_status text;
begin
    if p_local_time is null or p_local_time !~ '^(?:[01][0-9]|2[0-3]):[0-5][0-9]$' then
        raise exception 'Invalid local schedule time.';
    end if;
    if p_run_date is null or p_scheduled_for is null then
        raise exception 'Run date and scheduled timestamp are required.';
    end if;

    select *
      into v_schedule
      from public.studio_automation_schedules
     where id = p_schedule_id;

    if not found or v_schedule.enabled is not true then
        return pg_catalog.jsonb_build_object('status', 'disabled');
    end if;
    if v_schedule.execution_mode <> 'dry_run' then
        raise exception 'Only DRY_RUN jobs can be enqueued before owner-approved cutover.';
    end if;
    if v_schedule.timezone <> 'Asia/Amman' then
        raise exception 'Unsupported schedule timezone.';
    end if;

    v_weekday := pg_catalog.date_part('isodow', p_run_date::timestamp)::integer - 1;
    if not exists (
        select 1
          from pg_catalog.jsonb_array_elements(v_schedule.schedule_slots) as slot(value)
         where slot.value ->> 'local_time' = p_local_time
           and (slot.value -> 'weekdays') @> pg_catalog.jsonb_build_array(v_weekday)
    ) then
        return pg_catalog.jsonb_build_object('status', 'slot_not_enabled');
    end if;

    v_expected := (p_run_date::timestamp + p_local_time::time) at time zone 'Asia/Amman';
    if pg_catalog.abs(pg_catalog.date_part('epoch', p_scheduled_for - v_expected)) > 1 then
        raise exception 'Scheduled timestamp does not match the selected Asia/Amman slot.';
    end if;
    if pg_catalog.abs(pg_catalog.date_part('epoch', pg_catalog.now() - v_expected)) > 1500 then
        return pg_catalog.jsonb_build_object('status', 'outside_dispatch_window');
    end if;

    v_platform := case
        when v_schedule.target_key in ('facebook_news_generate', 'facebook_news_publish') then 'facebook'
        when v_schedule.target_key in ('instagram_reels_generate', 'instagram_reels_publish') then 'instagram'
        else null
    end;
    if v_platform is null then
        raise exception 'Unsupported automation target.';
    end if;

    v_slot_key := pg_catalog.to_char(p_run_date, 'YYYY-MM-DD') || ':' || p_local_time;

    -- Publish slots only expose already-approved, due platform jobs. They never
    -- create generic publish rows; those rows are created atomically on approval.
    if v_schedule.target_key in ('facebook_news_publish', 'instagram_reels_publish') then
        select coalesce(
                   pg_catalog.jsonb_agg(ready.id order by ready.scheduled_for, ready.created_at),
                   '[]'::jsonb
               )
          into v_job_ids
          from (
              select job.id, job.scheduled_for, job.created_at
                from public.studio_publish_jobs as job
                join public.studio_approvals as approval
                  on approval.id = job.approval_id
                 and approval.owner_user_id = job.owner_user_id
                join public.studio_drafts as draft
                  on draft.id = job.draft_id
                 and draft.owner_user_id = job.owner_user_id
               where job.owner_user_id = v_schedule.owner_user_id
                 and job.target_key = v_schedule.target_key
                 and job.platform = v_platform
                 and job.execution_mode = 'dry_run'
                 and job.attempts < job.max_attempts
                 and (
                     job.status in ('queued', 'failed_retryable')
                     or (
                         job.status = 'preparing'
                         and job.locked_until is not null
                         and job.locked_until < pg_catalog.now()
                         and job.publish_started_at is null
                     )
                 )
                 and job.scheduled_for <= pg_catalog.now()
                 and approval.status = 'approved'
                 and approval.draft_id = job.draft_id
                 and approval.scheduled_for = job.scheduled_for
                 and approval.target_platforms @> array[job.platform]::text[]
                 and draft.status = 'draft'
                 and draft.archived_at is null
                 and draft.payload_fingerprint = approval.payload_fingerprint
                 and job.payload_fingerprint = approval.payload_fingerprint
                 and job.payload ->> 'snapshot_source' = 'studio_approval'
                 and job.payload ->> 'payload_fingerprint' = approval.payload_fingerprint
                 and job.payload -> 'draft_snapshot' = draft.payload
                 and job.payload ->> 'approval_id' = approval.id::text
                 and job.payload ->> 'draft_id' = draft.id
                 and job.payload ->> 'target_key' = job.target_key
                 and job.payload ->> 'platform' = job.platform
                 and job.payload ->> 'execution_mode' = 'dry_run'
                 and job.media_asset_id is not distinct from draft.media_asset_id
               order by job.scheduled_for, job.created_at
          ) as ready;

        v_job_count := pg_catalog.jsonb_array_length(v_job_ids);
        v_first_job_id := nullif(v_job_ids ->> 0, '')::uuid;
        v_publish_status := case
            when v_job_count = 0 then 'skipped_waiting_approval'
            else 'approved_jobs_ready'
        end;

        update public.studio_automation_schedules
           set last_run_at = pg_catalog.now(),
               last_run_status = v_publish_status,
               last_error_code = null,
               last_job_id = v_first_job_id,
               updated_at = pg_catalog.now()
         where id = v_schedule.id
           and owner_user_id = v_schedule.owner_user_id
           and enabled = true
           and updated_at = v_schedule.updated_at;
        get diagnostics v_rows = row_count;
        if v_rows = 0 then
            return pg_catalog.jsonb_build_object('status', 'disabled_or_changed');
        end if;

        insert into public.studio_workflow_events (
            owner_user_id, event_type, metadata
        )
        values (
            v_schedule.owner_user_id,
            'publish_slot_checked',
            pg_catalog.jsonb_build_object(
                'target_key', v_schedule.target_key,
                'slot_key', v_slot_key,
                'status', v_publish_status,
                'due_approved_jobs', v_job_count
            )
        );

        return pg_catalog.jsonb_build_object(
            'status', v_publish_status,
            'job_ids', v_job_ids,
            'slot_key', v_slot_key,
            'target_key', v_schedule.target_key
        );
    end if;

    -- Generation targets still create one idempotent queue row per schedule slot.
    v_idempotency_key := pg_catalog.md5(v_schedule.target_key || '|' || v_slot_key);

    insert into public.studio_publish_jobs (
        group_id, owner_user_id, platform, idempotency_key, payload,
        status, scheduled_for, target_key, execution_mode, fencing_token
    )
    values (
        pg_catalog.gen_random_uuid(),
        v_schedule.owner_user_id,
        v_platform,
        v_idempotency_key,
        pg_catalog.jsonb_build_object(
            'target_key', v_schedule.target_key,
            'schedule_id', v_schedule.id,
            'slot_key', v_slot_key,
            'scheduled_for', v_expected,
            'execution_mode', 'dry_run',
            'require_approval', v_schedule.require_approval
        ),
        'queued',
        v_expected,
        v_schedule.target_key,
        'dry_run',
        0
    )
    on conflict (owner_user_id, idempotency_key, platform) do nothing
    returning id into v_job_id;

    v_inserted := found;
    if v_job_id is null then
        select id
          into v_job_id
          from public.studio_publish_jobs
         where owner_user_id = v_schedule.owner_user_id
           and idempotency_key = v_idempotency_key
           and platform = v_platform;
    end if;

    if v_inserted then
        insert into public.studio_workflow_events (
            owner_user_id, job_id, event_type, metadata
        )
        values (
            v_schedule.owner_user_id,
            v_job_id,
            'scheduled_job_enqueued',
            pg_catalog.jsonb_build_object(
                'target_key', v_schedule.target_key,
                'slot_key', v_slot_key,
                'execution_mode', 'dry_run'
            )
        );
        update public.studio_automation_schedules
           set last_run_at = pg_catalog.now(),
               last_run_status = 'queued',
               last_error_code = null,
               last_job_id = v_job_id,
               updated_at = pg_catalog.now()
         where id = v_schedule.id
           and owner_user_id = v_schedule.owner_user_id
           and enabled = true
           and updated_at = v_schedule.updated_at;
        get diagnostics v_rows = row_count;
        if v_rows = 0 then
            update public.studio_publish_jobs
               set status = 'cancelled',
                   error_code = 'schedule_changed_before_enqueue',
                   locked_until = null,
                   updated_at = pg_catalog.now()
             where id = v_job_id
               and status = 'queued';
            return pg_catalog.jsonb_build_object('status', 'disabled_or_changed');
        end if;
    end if;

    return pg_catalog.jsonb_build_object(
        'status', case when v_inserted then 'queued' else 'already_enqueued' end,
        'job_id', v_job_id,
        'slot_key', v_slot_key,
        'target_key', v_schedule.target_key
    );
end;
$function$;

create or replace function public.claim_studio_publish_job(
    p_owner_user_id uuid,
    p_job_id uuid
)
returns table (
    job_id uuid,
    owner_user_id uuid,
    platform text,
    target_key text,
    payload jsonb,
    media_asset_id uuid,
    draft_id text,
    approval_id uuid,
    execution_mode text,
    scheduled_for timestamptz,
    idempotency_key text,
    fencing_token bigint
)
language plpgsql
security definer
set search_path = pg_catalog
as $function$
begin
    return query
    with candidate as (
        select job.id
          from public.studio_publish_jobs as job
         where job.id = p_job_id
           and job.owner_user_id = p_owner_user_id
           and job.target_key is not null
           and job.execution_mode = 'dry_run'
           and job.attempts < job.max_attempts
           and (
                job.target_key not in ('facebook_news_publish', 'instagram_reels_publish')
                or (
                    job.approval_id is not null
                    and job.draft_id is not null
                    and job.payload_fingerprint is not null
                    and exists (
                        select 1
                          from public.studio_approvals as approval
                          join public.studio_drafts as draft
                            on draft.id = approval.draft_id
                           and draft.owner_user_id = approval.owner_user_id
                         where approval.id = job.approval_id
                           and approval.owner_user_id = p_owner_user_id
                           and approval.draft_id = job.draft_id
                           and approval.status = 'approved'
                           and approval.scheduled_for = job.scheduled_for
                           and approval.scheduled_for <= pg_catalog.now()
                           and approval.target_platforms @> array[job.platform]::text[]
                           and draft.status = 'draft'
                           and draft.archived_at is null
                           and draft.payload_fingerprint = approval.payload_fingerprint
                           and job.payload_fingerprint = approval.payload_fingerprint
                           and job.media_asset_id is not distinct from draft.media_asset_id
                           and job.target_key = case
                               when job.platform = 'facebook' then 'facebook_news_publish'
                               when job.platform = 'instagram' then 'instagram_reels_publish'
                               else null
                           end
                           and job.payload ->> 'schema_version' = '1'
                           and job.payload ->> 'schema_version' = '1'
                           and job.payload ->> 'snapshot_source' = 'studio_approval'
                           and job.payload ->> 'approval_id' = approval.id::text
                           and job.payload ->> 'draft_id' = draft.id
                           and job.payload ->> 'target_key' = job.target_key
                           and job.payload ->> 'platform' = job.platform
                           and job.payload ->> 'execution_mode' = 'dry_run'
                           and job.payload ->> 'payload_fingerprint' = approval.payload_fingerprint
                           and job.payload ->> 'preflight_idempotency_key' = approval.preflight_idempotency_key
                           and (job.payload ->> 'scheduled_for')::timestamptz = job.scheduled_for
                           and job.payload -> 'draft_snapshot' = draft.payload
                           and job.payload ->> 'media_asset_id' is not distinct from job.media_asset_id::text
                    )
                )
           )
           and (
                job.status in ('queued', 'failed_retryable')
                or (job.status = 'preparing'
                    and job.locked_until is not null
                    and job.locked_until < pg_catalog.now()
                    and job.publish_started_at is null)
           )
           and (job.scheduled_for is null or job.scheduled_for <= pg_catalog.now())
         for update of job skip locked
    )
    update public.studio_publish_jobs as job
       set status = 'preparing',
           attempts = job.attempts + 1,
           locked_until = pg_catalog.now() + interval '10 minutes',
           publish_started_at = null,
           fencing_token = job.fencing_token + 1,
           updated_at = pg_catalog.now()
      from candidate
     where job.id = candidate.id
       and job.owner_user_id = p_owner_user_id
    returning
        job.id, job.owner_user_id, job.platform, job.target_key, job.payload,
        job.media_asset_id, job.draft_id, job.approval_id, job.execution_mode,
        job.scheduled_for, job.idempotency_key, job.fencing_token;
end;
$function$;

create or replace function public.mark_studio_publish_job_started(
    p_owner_user_id uuid,
    p_job_id uuid,
    p_fencing_token bigint
)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_job public.studio_publish_jobs%rowtype;
    v_draft public.studio_drafts%rowtype;
    v_approval public.studio_approvals%rowtype;
    v_rows integer;
begin
    select * into v_job
      from public.studio_publish_jobs
     where id = p_job_id
       and owner_user_id = p_owner_user_id;
    if not found then
        raise exception 'stale_fencing_token_or_invalid_state'
            using errcode = 'P0001';
    end if;

    -- Preserve global lock order: draft, approval, then publish job.
    if v_job.target_key in ('facebook_news_publish', 'instagram_reels_publish') then
        select * into v_draft
          from public.studio_drafts
         where id = v_job.draft_id
           and owner_user_id = p_owner_user_id
         for update;
        if not found or v_draft.status <> 'draft' then
            raise exception 'approval_draft_is_not_publishable'
                using errcode = 'P0001';
        end if;

        select * into v_approval
          from public.studio_approvals
         where id = v_job.approval_id
           and owner_user_id = p_owner_user_id
         for update;
        if not found
           or v_draft.archived_at is not null
           or v_approval.status <> 'approved'
           or v_approval.draft_id <> v_job.draft_id
           or v_approval.scheduled_for <> v_job.scheduled_for
           or v_approval.scheduled_for > pg_catalog.now()
           or not (v_approval.target_platforms @> array[v_job.platform]::text[])
           or v_approval.payload_fingerprint <> v_draft.payload_fingerprint
           or v_job.payload_fingerprint <> v_approval.payload_fingerprint
           or v_job.media_asset_id is distinct from v_draft.media_asset_id
           or v_job.target_key is distinct from (
               case
                   when v_job.platform = 'facebook' then 'facebook_news_publish'
                   when v_job.platform = 'instagram' then 'instagram_reels_publish'
                   else null
               end
           )
           or v_job.payload ->> 'schema_version' <> '1'
           or v_job.payload ->> 'snapshot_source' <> 'studio_approval'
           or v_job.payload ->> 'approval_id' <> v_approval.id::text
           or v_job.payload ->> 'draft_id' <> v_draft.id
           or v_job.payload ->> 'target_key' <> v_job.target_key
           or v_job.payload ->> 'platform' <> v_job.platform
           or v_job.payload ->> 'execution_mode' <> 'dry_run'
           or v_job.payload ->> 'payload_fingerprint' <> v_approval.payload_fingerprint
           or v_job.payload ->> 'preflight_idempotency_key' <> v_approval.preflight_idempotency_key
           or (v_job.payload ->> 'scheduled_for')::timestamptz <> v_job.scheduled_for
           or v_job.payload ->> 'media_asset_id' is distinct from v_job.media_asset_id::text
           or v_job.payload -> 'draft_snapshot' <> v_draft.payload then
            raise exception 'approval_missing_stale_or_not_approved'
                using errcode = 'P0001';
        end if;
    end if;

    update public.studio_publish_jobs as job
       set status = 'publishing',
           publish_started_at = pg_catalog.now(),
           locked_until = pg_catalog.now() + interval '10 minutes',
           updated_at = pg_catalog.now()
     where job.id = p_job_id
       and job.owner_user_id = p_owner_user_id
       and job.execution_mode = 'dry_run'
       and job.status = 'preparing'
       and job.fencing_token = p_fencing_token
       and job.locked_until is not null
       and job.locked_until >= pg_catalog.now();

    get diagnostics v_rows = row_count;
    if v_rows = 0 then
        raise exception 'stale_fencing_token_or_invalid_state'
            using errcode = 'P0001';
    end if;
    return true;
end;
$function$;

create or replace function public.reconcile_stale_studio_publish_jobs(p_owner_user_id uuid)
returns integer
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_count integer;
begin
    with dry_run_stale as (
        update public.studio_publish_jobs as job
           set status = case
                   when job.attempts >= job.max_attempts then 'failed_permanent'
                   else 'failed_retryable'
               end,
               scheduled_for = case
                   when job.attempts >= job.max_attempts then job.scheduled_for
                   else pg_catalog.now() + pg_catalog.make_interval(
                       mins => least(30, pg_catalog.power(2::numeric, least(job.attempts, 5))::integer)
                   )
               end,
               error_code = 'dry_run_lease_expired',
               error_message = null,
               locked_until = null,
               updated_at = pg_catalog.now()
         where job.owner_user_id = p_owner_user_id
           and job.execution_mode = 'dry_run'
           and job.status in ('preparing', 'publishing')
           and job.locked_until is not null
           and job.locked_until < pg_catalog.now()
        returning job.id, job.owner_user_id, job.approval_id, job.status, job.fencing_token
    ), live_uncertain as (
        update public.studio_publish_jobs as job
           set status = 'uncertain',
               error_code = 'publish_lease_expired',
               error_message = null,
               locked_until = null,
               updated_at = pg_catalog.now()
         where job.owner_user_id = p_owner_user_id
           and job.execution_mode = 'live'
           and job.status = 'publishing'
           and job.locked_until is not null
           and job.locked_until < pg_catalog.now()
        returning job.id, job.owner_user_id, job.approval_id, job.status, job.fencing_token
    ), changed as (
        select * from dry_run_stale
        union all
        select * from live_uncertain
    ), logged as (
        insert into public.studio_workflow_events (
            owner_user_id, job_id, approval_id, event_type, metadata
        )
        select owner_user_id, id, approval_id,
               case when status = 'uncertain' then 'publish_job_uncertain' else 'publish_job_retry_scheduled' end,
               pg_catalog.jsonb_build_object('status', status, 'fencing_token', fencing_token)
          from changed
        returning id
    )
    select pg_catalog.count(*)::integer into v_count from logged;
    return v_count;
end;
$function$;

create or replace function public.finish_studio_publish_job(
    p_owner_user_id uuid,
    p_job_id uuid,
    p_fencing_token bigint,
    p_status text,
    p_platform_media_id text default null,
    p_platform_post_url text default null,
    p_error_code text default null
)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_job public.studio_publish_jobs%rowtype;
    v_draft public.studio_drafts%rowtype;
    v_approval public.studio_approvals%rowtype;
    v_rows integer;
    v_schedule_id uuid;
    v_final_status text;
    v_retry_at timestamptz;
    v_snapshot_valid boolean := true;
begin
    select * into v_job
      from public.studio_publish_jobs
     where id = p_job_id
       and owner_user_id = p_owner_user_id;
    if not found then
        return false;
    end if;

    -- Global lock order: draft, approval, then publish job.
    if v_job.draft_id is not null then
        select * into v_draft
          from public.studio_drafts
         where id = v_job.draft_id
           and owner_user_id = p_owner_user_id
         for update;
    end if;
    if v_job.approval_id is not null then
        select * into v_approval
          from public.studio_approvals
         where id = v_job.approval_id
           and owner_user_id = p_owner_user_id
         for update;
    end if;

    select * into v_job
      from public.studio_publish_jobs
     where id = p_job_id
       and owner_user_id = p_owner_user_id
     for update;
    if not found
       or v_job.fencing_token <> p_fencing_token
       or v_job.status <> 'publishing' then
        raise exception 'stale_fencing_token_or_invalid_state'
            using errcode = 'P0001';
    end if;

    if v_job.target_key in ('facebook_news_publish', 'instagram_reels_publish') then
        v_snapshot_valid :=
            v_draft.id is not null
            and v_draft.status = 'draft'
            and v_draft.archived_at is null
            and v_approval.id is not null
            and v_approval.status = 'approved'
            and v_approval.draft_id = v_job.draft_id
            and v_approval.scheduled_for = v_job.scheduled_for
            and v_approval.scheduled_for <= pg_catalog.now()
            and v_approval.target_platforms @> array[v_job.platform]::text[]
            and v_draft.payload_fingerprint = v_approval.payload_fingerprint
            and v_job.payload_fingerprint = v_approval.payload_fingerprint
            and v_job.media_asset_id is not distinct from v_draft.media_asset_id
            and v_job.target_key = case
                when v_job.platform = 'facebook' then 'facebook_news_publish'
                when v_job.platform = 'instagram' then 'instagram_reels_publish'
                else null
            end
            and v_job.payload ->> 'schema_version' = '1'
            and v_job.payload ->> 'snapshot_source' = 'studio_approval'
            and v_job.payload ->> 'approval_id' = v_approval.id::text
            and v_job.payload ->> 'draft_id' = v_draft.id
            and v_job.payload ->> 'target_key' = v_job.target_key
            and v_job.payload ->> 'platform' = v_job.platform
            and v_job.payload ->> 'execution_mode' = 'dry_run'
            and v_job.payload ->> 'payload_fingerprint' = v_approval.payload_fingerprint
            and v_job.payload ->> 'preflight_idempotency_key' = v_approval.preflight_idempotency_key
            and v_job.payload -> 'draft_snapshot' = v_draft.payload
            and v_job.payload ->> 'media_asset_id' is not distinct from v_job.media_asset_id::text;

        if not coalesce(v_snapshot_valid, false) then
            update public.studio_publish_jobs
               set status = case when execution_mode = 'dry_run' then 'cancelled' else 'uncertain' end,
                   error_code = 'approval_invalidated',
                   error_message = null,
                   locked_until = null,
                   completed_at = pg_catalog.now(),
                   updated_at = pg_catalog.now()
             where id = p_job_id
               and owner_user_id = p_owner_user_id
               and fencing_token = p_fencing_token
               and status = 'publishing';
            get diagnostics v_rows = row_count;
            if v_rows = 0 then
                raise exception 'stale_fencing_token_or_invalid_state'
                    using errcode = 'P0001';
            end if;
            insert into public.studio_workflow_events (
                owner_user_id, draft_id, approval_id, job_id, event_type, metadata
            )
            values (
                p_owner_user_id, v_job.draft_id, v_job.approval_id, p_job_id,
                case when v_job.execution_mode = 'dry_run' then 'publish_job_cancelled' else 'publish_job_uncertain' end,
                pg_catalog.jsonb_build_object('reason', 'approval_invalidated', 'fencing_token', p_fencing_token)
            );
            return false;
        end if;
    end if;

    if v_job.execution_mode = 'dry_run' then
        if p_status not in ('dry_run_completed', 'skipped_waiting_approval', 'failed_retryable', 'failed_permanent') then
            raise exception 'Unsupported DRY_RUN terminal status.';
        end if;
    elsif v_job.execution_mode = 'live' then
        if p_status not in ('completed', 'failed_retryable', 'failed_permanent', 'uncertain') then
            raise exception 'Unsupported live publish terminal status.';
        end if;
    else
        raise exception 'Unsupported job execution mode.';
    end if;

    if p_error_code is not null and p_error_code !~ '^[a-z0-9_.:-]{1,64}$' then
        raise exception 'Error code must be a safe machine-readable identifier.';
    end if;

    v_final_status := p_status;
    v_retry_at := null;
    if p_status = 'failed_retryable' then
        if v_job.attempts >= v_job.max_attempts then
            v_final_status := 'failed_permanent';
        else
            v_retry_at := pg_catalog.now() + pg_catalog.make_interval(
                mins => least(30, pg_catalog.power(2::numeric, least(v_job.attempts, 5))::integer)
            );
        end if;
    end if;

    update public.studio_publish_jobs as job
       set status = v_final_status,
           platform_media_id = p_platform_media_id,
           platform_post_url = p_platform_post_url,
           error_code = p_error_code,
           error_message = null,
           scheduled_for = coalesce(v_retry_at, job.scheduled_for),
           completed_at = case when v_final_status in ('dry_run_completed', 'completed', 'skipped_waiting_approval', 'failed_permanent', 'uncertain', 'cancelled') then pg_catalog.now() else null end,
           locked_until = null,
           updated_at = pg_catalog.now()
     where job.id = p_job_id
       and job.owner_user_id = p_owner_user_id
       and job.fencing_token = p_fencing_token
       and job.status = 'publishing';

    get diagnostics v_rows = row_count;
    if v_rows = 0 then
        raise exception 'stale_fencing_token_or_invalid_state'
            using errcode = 'P0001';
    end if;

    if v_job.approval_id is not null
       and v_final_status in ('dry_run_completed', 'completed')
       and not exists (
           select 1
             from public.studio_publish_jobs as pending_job
            where pending_job.owner_user_id = p_owner_user_id
              and pending_job.approval_id = v_job.approval_id
              and pending_job.status not in ('dry_run_completed', 'completed')
       ) then
        if v_final_status = 'dry_run_completed' and v_job.execution_mode = 'dry_run' then
            update public.studio_approvals
               set status = 'dry_run_completed',
                   completed_at = pg_catalog.now()
             where id = v_job.approval_id
               and owner_user_id = p_owner_user_id
               and status = 'approved';
        elsif v_final_status = 'completed' and v_job.execution_mode = 'live' then
            update public.studio_approvals
               set status = 'completed',
                   completed_at = pg_catalog.now()
             where id = v_job.approval_id
               and owner_user_id = p_owner_user_id
               and status = 'approved';
        end if;
    end if;

    if coalesce(v_job.payload ->> 'schedule_id', '') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
        v_schedule_id := (v_job.payload ->> 'schedule_id')::uuid;
        update public.studio_automation_schedules
           set last_run_at = pg_catalog.now(),
               last_run_status = v_final_status,
               last_error_code = p_error_code,
               last_job_id = p_job_id,
               updated_at = pg_catalog.now()
         where id = v_schedule_id
           and owner_user_id = p_owner_user_id;
    end if;

    insert into public.studio_workflow_events (
        owner_user_id, job_id, approval_id, event_type, metadata
    )
    values (
        p_owner_user_id, p_job_id, v_job.approval_id,
        'publish_job_' || v_final_status,
        pg_catalog.jsonb_build_object(
            'fencing_token', p_fencing_token,
            'execution_mode', v_job.execution_mode,
            'error_code', p_error_code,
            'retry_at', v_retry_at
        )
    );
    return true;
end;
$function$;

-- Lock down callable surfaces. The main-repository GitHub Actions worker and
-- backend routes invoke only the DB-gated RPCs as service_role.
alter function public.save_studio_draft(uuid, text, text, jsonb, text, uuid, text) owner to postgres;
alter function public.archive_studio_draft(uuid, text) owner to postgres;
alter function public.complete_studio_dry_run(uuid, uuid, text) owner to postgres;
alter function public.create_studio_approval(uuid, text, text, text, text, timestamptz, timestamptz, text[]) owner to postgres;
alter function public.decide_studio_approval(uuid, uuid, text, timestamptz, text) owner to postgres;
alter function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz) owner to postgres;
alter function public.save_studio_automation_schedule(uuid, text, boolean, text, boolean, text, jsonb, timestamptz) owner to postgres;
alter function public.claim_studio_publish_job(uuid, uuid) owner to postgres;
alter function public.mark_studio_publish_job_started(uuid, uuid, bigint) owner to postgres;
alter function public.reconcile_stale_studio_publish_jobs(uuid) owner to postgres;
alter function public.finish_studio_publish_job(uuid, uuid, bigint, text, text, text, text) owner to postgres;

revoke all on function public.save_studio_draft(uuid, text, text, jsonb, text, uuid, text)
    from public, anon, authenticated;
grant execute on function public.save_studio_draft(uuid, text, text, jsonb, text, uuid, text)
    to service_role;

revoke all on function public.archive_studio_draft(uuid, text)
    from public, anon, authenticated;
grant execute on function public.archive_studio_draft(uuid, text)
    to service_role;

revoke all on function public.complete_studio_dry_run(uuid, uuid, text)
    from public, anon, authenticated;
grant execute on function public.complete_studio_dry_run(uuid, uuid, text)
    to service_role;

revoke all on function public.create_studio_approval(uuid, text, text, text, text, timestamptz, timestamptz, text[])
    from public, anon, authenticated;
grant execute on function public.create_studio_approval(uuid, text, text, text, text, timestamptz, timestamptz, text[])
    to service_role;

revoke all on function public.decide_studio_approval(uuid, uuid, text, timestamptz, text)
    from public, anon, authenticated;
grant execute on function public.decide_studio_approval(uuid, uuid, text, timestamptz, text)
    to service_role;

revoke all on function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz)
    from public, anon, authenticated;
grant execute on function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz)
    to service_role;

revoke all on function public.save_studio_automation_schedule(uuid, text, boolean, text, boolean, text, jsonb, timestamptz)
    from public, anon, authenticated;
grant execute on function public.save_studio_automation_schedule(uuid, text, boolean, text, boolean, text, jsonb, timestamptz)
    to service_role;

revoke all on function public.claim_studio_publish_job(uuid, uuid)
    from public, anon, authenticated;
grant execute on function public.claim_studio_publish_job(uuid, uuid) to service_role;

revoke all on function public.mark_studio_publish_job_started(uuid, uuid, bigint)
    from public, anon, authenticated;
grant execute on function public.mark_studio_publish_job_started(uuid, uuid, bigint)
    to service_role;

revoke all on function public.reconcile_stale_studio_publish_jobs(uuid)
    from public, anon, authenticated;
grant execute on function public.reconcile_stale_studio_publish_jobs(uuid) to service_role;

revoke all on function public.finish_studio_publish_job(uuid, uuid, bigint, text, text, text, text)
    from public, anon, authenticated;
grant execute on function public.finish_studio_publish_job(uuid, uuid, bigint, text, text, text, text)
    to service_role;

comment on table public.studio_drafts is
    'Owner-scoped durable HT STUDIO drafts. Media references are protected by a restrictive FK.';
comment on table public.studio_approvals is
    'Durable approval decisions bound to an exact payload fingerprint.';
comment on table public.studio_workflow_events is
    'Append-only workflow audit events; metadata must never contain secrets or tokens.';
comment on table public.studio_automation_schedules is
    'One owner-scoped schedule per automation target; disabled and dry_run by default.';

commit;
