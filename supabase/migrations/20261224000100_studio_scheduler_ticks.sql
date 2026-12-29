-- The database times the publish slots.
--
-- GitHub delivers the scheduled workflow hours late, so slots were missed even with
-- a six-hour catch-up. With this migration pg_cron can ask every minute whether a
-- publish slot is due and, when one is, pg_net wakes the control API with a one-time
-- tick id. The control API accepts the tick once and runs the due publish slots with
-- the same worker code. The GitHub workflow stays as a second, slower path.
--
-- Apply only through a separately approved production migration. This file creates
-- the pieces and schedules nothing: starting the job is a deployment step, because
-- it carries the URL of one deployment (docs/SCHEDULER_TICKS.md).

create extension if not exists pg_cron with schema pg_catalog;
grant usage on schema cron to postgres;
grant all privileges on all tables in schema cron to postgres;
create extension if not exists pg_net with schema extensions;

create table if not exists public.studio_scheduler_ticks (
    id uuid primary key default gen_random_uuid(),
    reason text not null check (reason in ('slot_due', 'job_active')),
    created_at timestamptz not null default now(),
    request_id bigint,
    received_at timestamptz,
    finished_at timestamptz,
    outcome text check (outcome in ('completed', 'no_op', 'failed', 'blocked', 'busy')),
    detail jsonb not null default '{}'::jsonb
);

create index if not exists studio_scheduler_ticks_created_at_idx
    on public.studio_scheduler_ticks (created_at desc);

alter table public.studio_scheduler_ticks enable row level security;
revoke all on table public.studio_scheduler_ticks from public, anon, authenticated;
grant select, insert, update, delete on table public.studio_scheduler_ticks to service_role;

comment on table public.studio_scheduler_ticks is
'Wake-ups the database sent to the control API for due publish slots. The id is the one-time token of a wake-up: it is accepted once, within ten minutes. Rows older than 30 days are removed.';

-- Why a wake-up is needed now, or null. Mirrors workers.runner._candidate_due_slots
-- for publish targets: a slot of the current Amman day counts from its time (25
-- minutes earlier for a schedule without a next-run pointer) until six hours later,
-- unless the schedule already handled it or was saved after it. 'job_active' keeps
-- the service awake while a claimed publish job still holds its lease.
create or replace function public.studio_scheduler_tick_reason(p_now timestamptz default now())
returns text
language sql
stable
set search_path = ''
as $$
    with clock as (
        select (p_now at time zone 'Asia/Amman') as local_now
    ),
    due_slots as (
        select s.id
          from public.studio_automation_schedules s
         cross join clock
         cross join lateral pg_catalog.jsonb_array_elements(
                   case when pg_catalog.jsonb_typeof(s.schedule_slots) = 'array'
                        then s.schedule_slots else '[]'::jsonb end
               ) as slot(item)
         cross join lateral (
                select case
                           when slot.item->>'local_time' ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'
                           then ((clock.local_now::date + (slot.item->>'local_time')::time)
                                 at time zone 'Asia/Amman')
                       end as slot_start
               ) slot_time
         where s.enabled is true
           and s.require_approval is true
           and s.timezone = 'Asia/Amman'
           and s.target_key in ('facebook_news_publish', 'instagram_reels_publish', 'youtube_video_publish')
           and s.execution_mode in ('dry_run', 'live')
           and s.approval_mode in ('manual', 'auto')
           and pg_catalog.jsonb_typeof(slot.item->'weekdays') = 'array'
           and (slot.item->'weekdays') @> pg_catalog.to_jsonb(extract(isodow from clock.local_now)::integer - 1)
           and slot_time.slot_start is not null
           and p_now >= slot_time.slot_start
                        - case when s.next_run_at is null then interval '25 minutes' else interval '0' end
           and p_now <= slot_time.slot_start + interval '6 hours'
           and (s.last_run_at is null or s.last_run_at < slot_time.slot_start)
           and (s.next_run_at is null or slot_time.slot_start >= s.next_run_at - interval '1 second')
    )
    select case
        when exists (select 1 from due_slots) then 'slot_due'
        when exists (
            select 1
              from public.studio_publish_jobs j
             where j.status in ('preparing', 'publishing')
               and j.locked_until is not null
               and j.locked_until > p_now
        ) then 'job_active'
    end
$$;

-- Called every minute by pg_cron. Sends at most one wake-up per five minutes and
-- none while nothing is due, so the free web service sleeps between slots.
create or replace function public.send_studio_scheduler_tick(p_url text)
returns jsonb
language plpgsql
set search_path = ''
as $$
declare
    v_reason text;
    v_tick_id uuid;
    v_request_id bigint;
begin
    if p_url is null or p_url !~ '^https://[a-z0-9.-]+(:[0-9]{1,5})?/[A-Za-z0-9/_.-]*$' then
        raise exception 'scheduler_tick_url_invalid';
    end if;

    v_reason := public.studio_scheduler_tick_reason(pg_catalog.now());
    if v_reason is null then
        return pg_catalog.jsonb_build_object('status', 'idle');
    end if;

    if exists (
        select 1
          from public.studio_scheduler_ticks t
         where t.created_at > pg_catalog.now() - interval '5 minutes'
    ) then
        return pg_catalog.jsonb_build_object('status', 'waiting', 'reason', v_reason);
    end if;

    delete from public.studio_scheduler_ticks
     where created_at < pg_catalog.now() - interval '30 days';

    insert into public.studio_scheduler_ticks (reason)
    values (v_reason)
    returning id into v_tick_id;

    -- A sleeping free web service takes about a minute to start, so the request waits for it.
    v_request_id := net.http_post(
        url := p_url,
        body := pg_catalog.jsonb_build_object('tick_id', v_tick_id),
        headers := pg_catalog.jsonb_build_object('Content-Type', 'application/json'),
        timeout_milliseconds := 150000
    );

    update public.studio_scheduler_ticks
       set request_id = v_request_id
     where id = v_tick_id;

    return pg_catalog.jsonb_build_object('status', 'sent', 'reason', v_reason, 'request_id', v_request_id);
end;
$$;

-- The control API accepts a wake-up: true once per tick, and only while it is fresh.
create or replace function public.consume_studio_scheduler_tick(p_tick_id uuid)
returns boolean
language plpgsql
set search_path = ''
as $$
declare
    v_count integer;
begin
    update public.studio_scheduler_ticks
       set received_at = pg_catalog.now()
     where id = p_tick_id
       and received_at is null
       and created_at > pg_catalog.now() - interval '10 minutes';
    get diagnostics v_count = row_count;
    return v_count = 1;
end;
$$;

create or replace function public.finish_studio_scheduler_tick(
    p_tick_id uuid,
    p_outcome text,
    p_detail jsonb
)
returns boolean
language plpgsql
set search_path = ''
as $$
declare
    v_count integer;
begin
    update public.studio_scheduler_ticks
       set finished_at = pg_catalog.now(),
           outcome = p_outcome,
           detail = coalesce(p_detail, '{}'::jsonb)
     where id = p_tick_id
       and received_at is not null
       and finished_at is null;
    get diagnostics v_count = row_count;
    return v_count = 1;
end;
$$;

revoke all on function public.studio_scheduler_tick_reason(timestamptz) from public, anon, authenticated;
revoke all on function public.send_studio_scheduler_tick(text) from public, anon, authenticated, service_role;
revoke all on function public.consume_studio_scheduler_tick(uuid) from public, anon, authenticated;
revoke all on function public.finish_studio_scheduler_tick(uuid, text, jsonb) from public, anon, authenticated;
grant execute on function public.studio_scheduler_tick_reason(timestamptz) to service_role;
grant execute on function public.consume_studio_scheduler_tick(uuid) to service_role;
grant execute on function public.finish_studio_scheduler_tick(uuid, text, jsonb) to service_role;
