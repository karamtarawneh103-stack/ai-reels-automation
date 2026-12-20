-- Wave 3F: enable owner-controlled live/manual/automatic scheduling.
-- This migration is additive; the Wave 2B migration remains immutable.
begin;
set local lock_timeout = '5s';
set local statement_timeout = '60s';

alter table public.studio_automation_schedules
    add column if not exists approval_mode text not null default 'manual';

alter table public.studio_automation_schedules
    add constraint studio_automation_schedules_approval_mode_valid
    check (approval_mode in ('manual', 'auto'));

alter table public.studio_publish_jobs
    drop constraint if exists studio_publish_jobs_approval_binding_required;

alter table public.studio_publish_jobs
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
            and execution_mode in ('dry_run', 'live')
            and coalesce(payload ->> 'schema_version', '') = '1'
            and coalesce(payload ->> 'snapshot_source', '') = 'studio_approval'
            and coalesce(payload ->> 'approval_id', '') = approval_id::text
            and coalesce(payload ->> 'draft_id', '') = draft_id
            and coalesce(payload ->> 'target_key', '') = target_key
            and coalesce(payload ->> 'platform', '') = platform
            and coalesce(payload ->> 'execution_mode', '') = execution_mode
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

drop function if exists public.save_studio_automation_schedule(uuid, text, boolean, text, boolean, text, jsonb, timestamptz);

create or replace function public.save_studio_automation_schedule(
    p_owner_user_id uuid,
    p_target_key text,
    p_enabled boolean,
    p_execution_mode text,
    p_approval_mode text,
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
    if p_execution_mode is null or p_execution_mode not in ('dry_run', 'live') then
        raise exception 'Unsupported automation execution mode.';
    end if;
    if p_approval_mode is null or p_approval_mode not in ('manual', 'auto') then
        raise exception 'Unsupported approval mode.';
    end if;
    if p_require_approval is not true then
        raise exception 'A recorded approval is mandatory for every publication.';
    end if;
    if p_target_key in ('facebook_news_generate', 'instagram_reels_generate')
       and (p_execution_mode <> 'dry_run' or p_approval_mode <> 'manual') then
        raise exception 'Generation schedules must remain manual DRY_RUN jobs.';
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
        owner_user_id, target_key, enabled, execution_mode, approval_mode, require_approval,
        timezone, schedule_slots, next_run_at
    )
    values (
        p_owner_user_id, p_target_key, p_enabled, p_execution_mode, p_approval_mode, p_require_approval,
        'Asia/Amman', p_schedule_slots, p_next_run_at
    )
    on conflict (owner_user_id, target_key)
    do update set
        enabled = excluded.enabled,
        execution_mode = excluded.execution_mode,
        approval_mode = excluded.approval_mode,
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
            'execution_mode', p_execution_mode,
            'approval_mode', p_approval_mode,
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
        'approval_mode', v_schedule.approval_mode,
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
    if v_schedule.execution_mode not in ('dry_run', 'live') then
        raise exception 'Unsupported schedule execution mode.';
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
                 and job.execution_mode = v_schedule.execution_mode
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
                 and job.payload ->> 'execution_mode' = v_schedule.execution_mode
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
           and job.execution_mode in ('dry_run', 'live')
           and exists (
                select 1
                  from public.studio_automation_schedules as schedule
                 where schedule.owner_user_id = job.owner_user_id
                   and schedule.target_key = job.target_key
                   and schedule.enabled is true
                   and schedule.require_approval is true
                   and schedule.execution_mode = job.execution_mode
                   and (
                        job.target_key not in ('facebook_news_publish', 'instagram_reels_publish')
                        or exists (
                            select 1
                              from public.studio_workflow_events as event
                             where event.owner_user_id = job.owner_user_id
                               and event.approval_id = job.approval_id
                               and event.event_type = case
                                    when schedule.approval_mode = 'auto' then 'auto_approved'
                                    else 'approval_approved'
                               end
                        )
                   )
           )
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
                           and job.payload ->> 'execution_mode' = job.execution_mode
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
           or v_job.payload ->> 'execution_mode' <> v_job.execution_mode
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
       and job.execution_mode in ('dry_run', 'live')
       and exists (
            select 1
              from public.studio_automation_schedules as schedule
             where schedule.owner_user_id = job.owner_user_id
               and schedule.target_key = job.target_key
               and schedule.enabled is true
               and schedule.require_approval is true
               and schedule.execution_mode = job.execution_mode
               and (
                    job.target_key not in ('facebook_news_publish', 'instagram_reels_publish')
                    or exists (
                        select 1
                          from public.studio_workflow_events as event
                         where event.owner_user_id = job.owner_user_id
                           and event.approval_id = job.approval_id
                           and event.event_type = case
                                when schedule.approval_mode = 'auto' then 'auto_approved'
                                else 'approval_approved'
                           end
                    )
               )
       )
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
            and v_job.payload ->> 'execution_mode' = v_job.execution_mode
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

create or replace function public.decide_studio_approval_with_schedule_mode(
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
    v_result jsonb;
    v_approval public.studio_approvals%rowtype;
    v_execution_mode text;
    v_mode_count integer;
    v_approval_mode text;
    v_approval_mode_count integer;
begin
    v_result := public.decide_studio_approval(
        p_owner_user_id,
        p_approval_id,
        p_decision,
        p_preflight_checked_at,
        p_decision_note
    );

    if p_decision <> 'approved' or v_result ->> 'status' <> 'approved' then
        return v_result;
    end if;

    select *
      into v_approval
      from public.studio_approvals
     where id = p_approval_id
       and owner_user_id = p_owner_user_id;
    if not found then
        raise exception 'Approval not found for owner.';
    end if;

    select
        count(distinct case
            when schedule.enabled is true and schedule.require_approval is true
                then schedule.execution_mode
            else 'dry_run'
        end),
        min(case
            when schedule.enabled is true and schedule.require_approval is true
                then schedule.execution_mode
            else 'dry_run'
        end),
        count(distinct case
            when schedule.enabled is true and schedule.require_approval is true
                then schedule.approval_mode
            else 'manual'
        end),
        min(case
            when schedule.enabled is true and schedule.require_approval is true
                then schedule.approval_mode
            else 'manual'
        end)
      into v_mode_count, v_execution_mode, v_approval_mode_count, v_approval_mode
      from pg_catalog.unnest(v_approval.target_platforms) as target(platform)
      left join public.studio_automation_schedules as schedule
        on schedule.owner_user_id = p_owner_user_id
       and schedule.target_key = case
            when target.platform = 'facebook' then 'facebook_news_publish'
            when target.platform = 'instagram' then 'instagram_reels_publish'
            else null
       end;

    if v_mode_count <> 1
       or v_approval_mode_count <> 1
       or v_execution_mode not in ('dry_run', 'live')
       or v_approval_mode not in ('manual', 'auto') then
        raise exception 'Mixed or unsupported target schedule modes; split the approval by platform.';
    end if;

    if p_decision_note = 'auto_approved' and v_approval_mode <> 'auto' then
        raise exception 'Automatic approval requires approval_mode=auto for every enabled target.';
    end if;
    if p_decision_note is distinct from 'auto_approved' and v_approval_mode = 'auto' then
        raise exception 'This target requires the automatic approval path.';
    end if;

    update public.studio_publish_jobs as job
       set execution_mode = v_execution_mode,
           payload = pg_catalog.jsonb_set(
               job.payload,
               '{execution_mode}',
               pg_catalog.to_jsonb(v_execution_mode),
               true
           ),
           updated_at = pg_catalog.now()
     where job.owner_user_id = p_owner_user_id
       and job.approval_id = p_approval_id
       and job.status = 'queued';

    return v_result;
end;
$function$;

create or replace function public.auto_approve_studio_approval(
    p_owner_user_id uuid,
    p_approval_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_approval public.studio_approvals%rowtype;
    v_schedule_count integer;
    v_mode_count integer;
    v_execution_mode text;
    v_decision jsonb;
begin
    select *
      into v_approval
      from public.studio_approvals
     where id = p_approval_id
       and owner_user_id = p_owner_user_id
     for update;
    if not found then
        raise exception 'Approval not found for owner.';
    end if;
    if v_approval.status <> 'pending' then
        return pg_catalog.jsonb_build_object(
            'status', v_approval.status,
            'already_decided', true,
            'auto_approved', false
        );
    end if;
    if v_approval.target_platforms is null
       or pg_catalog.cardinality(v_approval.target_platforms) < 1
       or pg_catalog.cardinality(v_approval.target_platforms) > 2
       or exists (
            select 1
              from pg_catalog.unnest(v_approval.target_platforms) as target(platform)
             where target.platform not in ('facebook', 'instagram')
       ) then
        raise exception 'Automatic approval supports Facebook and Instagram only.';
    end if;

    select count(*),
           count(distinct schedule.execution_mode),
           min(schedule.execution_mode)
      into v_schedule_count, v_mode_count, v_execution_mode
      from pg_catalog.unnest(v_approval.target_platforms) as target(platform)
      join public.studio_automation_schedules as schedule
        on schedule.owner_user_id = p_owner_user_id
       and schedule.target_key = case
            when target.platform = 'facebook' then 'facebook_news_publish'
            when target.platform = 'instagram' then 'instagram_reels_publish'
            else null
       end
     where schedule.enabled is true
       and schedule.approval_mode = 'auto'
       and schedule.require_approval is true
       and schedule.execution_mode in ('dry_run', 'live');

    if v_schedule_count <> pg_catalog.cardinality(v_approval.target_platforms)
       or v_mode_count <> 1
       or v_execution_mode not in ('dry_run', 'live') then
        return pg_catalog.jsonb_build_object(
            'status', 'manual_approval_required',
            'auto_approved', false
        );
    end if;

    v_decision := public.decide_studio_approval_with_schedule_mode(
        p_owner_user_id,
        p_approval_id,
        'approved',
        v_approval.preflight_checked_at,
        'auto_approved'
    );

    insert into public.studio_workflow_events (
        owner_user_id, draft_id, approval_id, event_type, metadata
    )
    select
        p_owner_user_id,
        v_approval.draft_id,
        p_approval_id,
        'auto_approved',
        pg_catalog.jsonb_build_object(
            'target_platforms', v_approval.target_platforms,
            'execution_mode', v_execution_mode,
            'approval_mode', 'auto'
        )
    where not exists (
        select 1
          from public.studio_workflow_events as event
         where event.owner_user_id = p_owner_user_id
           and event.approval_id = p_approval_id
           and event.event_type = 'auto_approved'
    );

    return pg_catalog.jsonb_build_object(
        'id', p_approval_id,
        'status', 'approved',
        'auto_approved', true,
        'execution_mode', v_execution_mode,
        'decision', v_decision
    );
end;
$function$;

create or replace function public.enforce_live_studio_publish_schedule()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_schedule public.studio_automation_schedules%rowtype;
    v_approval public.studio_approvals%rowtype;
begin
    if old.execution_mode = 'live' and new.execution_mode <> 'live' then
        raise exception 'A live publish job cannot be downgraded.';
    end if;

    if new.execution_mode <> 'live'
       or new.status not in ('preparing', 'publishing') then
        return new;
    end if;

    select *
      into v_schedule
      from public.studio_automation_schedules as schedule
     where schedule.owner_user_id = new.owner_user_id
       and schedule.target_key = new.target_key
     for share;

    if not found
       or v_schedule.enabled is not true
       or v_schedule.execution_mode <> 'live'
       or v_schedule.require_approval is not true then
        raise exception 'Live publication is not enabled for this owner target.';
    end if;

    select *
      into v_approval
      from public.studio_approvals as approval
     where approval.id = new.approval_id
       and approval.owner_user_id = new.owner_user_id
     for share;

    if not found
       or v_approval.status <> 'approved'
       or v_approval.draft_id <> new.draft_id
       or v_approval.payload_fingerprint <> new.payload_fingerprint
       or v_approval.scheduled_for <> new.scheduled_for
       or not (new.platform = any(v_approval.target_platforms)) then
        raise exception 'A matching approved studio_approvals row is required for LIVE.';
    end if;

    if not exists (
        select 1
          from public.studio_workflow_events as event
         where event.owner_user_id = new.owner_user_id
           and event.approval_id = new.approval_id
           and event.event_type = case
                when v_schedule.approval_mode = 'auto' then 'auto_approved'
                else 'approval_approved'
           end
    ) then
        raise exception 'The matching approval provenance event is missing.';
    end if;

    if coalesce(new.payload ->> 'execution_mode', '') <> 'live'
       or coalesce(new.payload ->> 'payload_fingerprint', '') <> new.payload_fingerprint
       or coalesce(new.payload ->> 'approval_id', '') <> new.approval_id::text
       or coalesce(new.payload ->> 'draft_id', '') <> new.draft_id
       or coalesce(new.payload ->> 'snapshot_source', '') <> 'studio_approval'
       or coalesce(new.payload ->> 'schema_version', '') <> '1' then
        raise exception 'Live publish snapshot binding failed.';
    end if;

    return new;
end;
$function$;

drop trigger if exists studio_publish_jobs_live_schedule_guard on public.studio_publish_jobs;
create trigger studio_publish_jobs_live_schedule_guard
before update of status, execution_mode, payload
on public.studio_publish_jobs
for each row
execute function public.enforce_live_studio_publish_schedule();

alter function public.save_studio_automation_schedule(uuid, text, boolean, text, text, boolean, text, jsonb, timestamptz) owner to postgres;
alter function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz) owner to postgres;
alter function public.claim_studio_publish_job(uuid, uuid) owner to postgres;
alter function public.mark_studio_publish_job_started(uuid, uuid, bigint) owner to postgres;
alter function public.finish_studio_publish_job(uuid, uuid, bigint, text, text, text, text) owner to postgres;
alter function public.decide_studio_approval_with_schedule_mode(uuid, uuid, text, timestamptz, text) owner to postgres;
alter function public.auto_approve_studio_approval(uuid, uuid) owner to postgres;
alter function public.enforce_live_studio_publish_schedule() owner to postgres;

revoke all on function public.save_studio_automation_schedule(uuid, text, boolean, text, text, boolean, text, jsonb, timestamptz) from public, anon, authenticated;
revoke all on function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz) from public, anon, authenticated;
revoke all on function public.claim_studio_publish_job(uuid, uuid) from public, anon, authenticated;
revoke all on function public.finish_studio_publish_job(uuid, uuid, bigint, text, text, text, text) from public, anon, authenticated;
revoke all on function public.mark_studio_publish_job_started(uuid, uuid, bigint) from public, anon, authenticated;
revoke all on function public.decide_studio_approval_with_schedule_mode(uuid, uuid, text, timestamptz, text) from public, anon, authenticated;
revoke all on function public.auto_approve_studio_approval(uuid, uuid) from public, anon, authenticated;
revoke all on function public.enforce_live_studio_publish_schedule() from public, anon, authenticated;

grant execute on function public.save_studio_automation_schedule(uuid, text, boolean, text, text, boolean, text, jsonb, timestamptz) to service_role;
grant execute on function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz) to service_role;
grant execute on function public.claim_studio_publish_job(uuid, uuid) to service_role;
grant execute on function public.finish_studio_publish_job(uuid, uuid, bigint, text, text, text, text) to service_role;
grant execute on function public.mark_studio_publish_job_started(uuid, uuid, bigint) to service_role;
grant execute on function public.decide_studio_approval_with_schedule_mode(uuid, uuid, text, timestamptz, text) to service_role;
grant execute on function public.auto_approve_studio_approval(uuid, uuid) to service_role;

commit;
