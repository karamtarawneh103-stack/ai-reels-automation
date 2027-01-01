-- Keep the free web service awake during the owner's working hours (Amman time).
--
-- A free Render web service sleeps after 15 minutes without a request and takes about a
-- minute to wake, so the first page load of a visit is slow. pg_cron calls this function
-- every 10 minutes; inside the window pg_net asks GET /health, outside it nothing is sent.
-- The service therefore still sleeps at night, and the monthly free instance hours are not
-- used up: 18 hours a day is about 558 of the 750 free hours. Publish slots do not depend
-- on this: the scheduler tick (20261224000100) wakes the service whenever a slot is due.
--
-- This migration schedules nothing. docs/SCHEDULER_TICKS.md has the statement that turns
-- the job on, the one that turns it off, and how to change the hours.

create or replace function public.send_studio_keep_warm(
    p_url text,
    p_from_hour integer default 6,
    p_to_hour integer default 24
)
returns jsonb
language plpgsql
set search_path = ''
as $$
declare
    v_hour integer;
    v_request_id bigint;
begin
    if p_url is null or p_url !~ '^https://[a-z0-9.-]+(:[0-9]{1,5})?/health$' then
        raise exception 'keep_warm_url_invalid';
    end if;

    if p_from_hour is null or p_to_hour is null
       or p_from_hour < 0 or p_to_hour > 24 or p_from_hour >= p_to_hour then
        raise exception 'keep_warm_window_invalid';
    end if;

    v_hour := extract(hour from (pg_catalog.now() at time zone 'Asia/Amman'))::integer;
    if v_hour < p_from_hour or v_hour >= p_to_hour then
        return pg_catalog.jsonb_build_object('status', 'outside_window', 'amman_hour', v_hour);
    end if;

    v_request_id := net.http_get(url := p_url, timeout_milliseconds := 60000);
    return pg_catalog.jsonb_build_object('status', 'sent', 'amman_hour', v_hour, 'request_id', v_request_id);
end;
$$;

revoke all on function public.send_studio_keep_warm(text, integer, integer)
    from public, anon, authenticated, service_role;
