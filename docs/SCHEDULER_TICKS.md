# Publish slots on time: the database tick

GitHub delivers the scheduled workflow late, often by several hours, so a publish
slot could pass its six-hour catch-up time without a single run. The database now
does the timing for publish slots; the workflow stays as a second, slower path.

## How it works

1. `pg_cron` runs `public.send_studio_scheduler_tick(<url>)` every minute.
2. The function asks `public.studio_scheduler_tick_reason()` whether a wake-up is
   needed. It returns `slot_due` when an enabled publish schedule has a slot of the
   current Amman day that is due and not yet handled (the same rule as
   `workers.runner._candidate_due_slots`), `job_active` while a claimed publish job
   still holds its lease, and nothing otherwise. Nothing due means no request, so a
   free web service sleeps between slots.
3. When a wake-up is needed and none was sent in the last five minutes, the function
   stores a row in `public.studio_scheduler_ticks` and `pg_net` posts
   `{"tick_id": "<row id>"}` to `POST /api/v1/internal/scheduler/tick`. The request
   waits up to 150 seconds, enough for a sleeping service to start.
4. The control API accepts a tick id once, within ten minutes of its creation
   (`consume_studio_scheduler_tick`), answers `202`, and runs
   `workers.runner.run_scheduled_publish_slots` in the background. The outcome is
   written back on the tick row (`finish_studio_scheduler_tick`).

There is no shared secret. A tick id is a random UUID stored in a table that only
the service role can read; it works once and expires. The route does nothing for
any other request, and limits attempts to 20 a minute.

Only publish targets run here. Generation needs Gemini and FFmpeg and stays with
`.github/workflows/ht-studio-automation.yml`. The two paths can overlap: a slot is
enqueued once per schedule and a job is claimed under a lease.

The web service needs the same settings the worker reads: `SUPABASE_URL`,
`SUPABASE_SERVICE_ROLE_KEY` (or `SUPABASE_SERVICE_KEY`), `TOKEN_ENCRYPTION_KEY` and
`HT_STUDIO_ALLOWED_USER_IDS`.

## Turn it on

After the migration is applied and the web service runs this code, in the SQL
editor (replace the host with the deployment's own):

```sql
select cron.schedule(
  'ht-studio-scheduler-tick',
  '* * * * *',
  $$select public.send_studio_scheduler_tick('https://<web-service-host>/api/v1/internal/scheduler/tick')$$
);

-- pg_cron never trims its own history.
select cron.schedule(
  'ht-studio-cron-history-cleanup',
  '17 3 * * *',
  $$delete from cron.job_run_details where end_time < now() - interval '7 days'$$
);
```

## Turn it off

```sql
select cron.unschedule('ht-studio-scheduler-tick');
```

Disabling every schedule (the emergency stop) also stops the wake-ups, because
nothing is due.

## Keep the service awake in working hours

A free Render web service sleeps after 15 minutes without a request, and the first page
load after that takes about a minute. `public.send_studio_keep_warm(<url>, <from>, <to>)`
(migration `20270101000100`) asks `GET /health` when the Amman hour is inside the window
and does nothing outside it. Keep-warm runs with two scheduled jobs:

- `ht-studio-keep-warm`: 06:00 to 24:00 Amman time (default window).
- `ht-studio-keep-warm-night`: 00:00 to 04:00 Amman time via `send_studio_keep_warm(url, 0, 4)`.

Together they cover 22 hours a day, about 682 of the 750 free instance hours a month
(the service still sleeps from 04:00 to 06:00). Do not widen it to the whole day: 24 hours
a day is 744 hours and leaves no margin.

Turn it on (replace the host with the deployment's own):

```sql
select cron.schedule(
  'ht-studio-keep-warm',
  '*/10 * * * *',
  $$select public.send_studio_keep_warm('https://<web-service-host>/health')$$
);

select cron.schedule(
  'ht-studio-keep-warm-night',
  '*/10 * * * *',
  $$select public.send_studio_keep_warm('https://<web-service-host>/health', 0, 4)$$
);
```

Change the hours by scheduling the same job name again with a window, for example 07:00
to 23:00: `public.send_studio_keep_warm('https://<web-service-host>/health', 7, 23)`.

Turn it off:

```sql
select cron.unschedule('ht-studio-keep-warm');
select cron.unschedule('ht-studio-keep-warm-night');
```

## Read the log

```sql
select created_at, reason, received_at, finished_at, outcome, detail
  from public.studio_scheduler_ticks
 order by created_at desc
 limit 20;
```

- `received_at` empty: the request did not reach the service in time. The HTTP
  result is in `net._http_response` (kept six hours) under the row's `request_id`.
- `outcome`: `completed` (something ran), `no_op` (nothing to run, for example no
  approved post for the slot), `blocked` or `failed` (see `detail.error_code` and
  the per-target results), `busy` (an earlier tick was still running).

Rows older than 30 days are removed when a new tick is sent.
