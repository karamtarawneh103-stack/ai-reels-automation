-- Generation slots remain eligible through the end of the same Asia/Amman local day.
-- GitHub scheduled workflow deliveries can arrive more than 6 hours after a morning
-- generation slot. Generation targets (facebook_news_generate, instagram_reels_generate)
-- only produce drafts in dry_run mode and are idempotent per (owner, target, slot_key),
-- so keeping them eligible until 24:00 Asia/Amman prevents missed daily drafts without
-- carrying slots into the next day. Publish targets stay capped at 6 hours late.
-- Apart from that window check, the function is identical to the one in
-- 20261223000100_studio_schedule_catch_up.sql.
begin;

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
    -- Up to 25 minutes early (scheduler jitter). Generation targets remain eligible
    -- through the end of the same Asia/Amman local day; publish targets stay capped at 6 hours.
    if pg_catalog.date_part('epoch', pg_catalog.now() - v_expected) < -1500 then
        return pg_catalog.jsonb_build_object('status', 'outside_dispatch_window');
    end if;
    if v_schedule.target_key in ('facebook_news_generate', 'instagram_reels_generate') then
        if pg_catalog.now() >= ((p_run_date + 1)::timestamp at time zone 'Asia/Amman') then
            return pg_catalog.jsonb_build_object('status', 'outside_dispatch_window');
        end if;
    elsif pg_catalog.date_part('epoch', pg_catalog.now() - v_expected) > 21600 then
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

alter function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz) owner to postgres;
revoke all on function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz) from public, anon, authenticated;
grant execute on function public.enqueue_scheduled_studio_job(uuid, date, text, timestamptz) to service_role;

commit;
