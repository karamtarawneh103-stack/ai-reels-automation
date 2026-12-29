# HT STUDIO

An owner-only Arabic studio for preparing content once and publishing it to
YouTube, a Facebook Page and Instagram, immediately or on a schedule.

## What is in this repository

| Path | What it is |
| --- | --- |
| `control_api/` | FastAPI service: the dashboard (`dashboard.html`, `static/`) and the `/api/v1` endpoints behind it |
| `workers/` | Scheduled automation: content generators, platform publishers and the job runner |
| `supabase/migrations/` | Database schema, functions and access rules |
| `tests/` | Python unit tests and Node runtime tests for the dashboard scripts |
| `docs/` | Setup and security notes |
| `legacy/` | The original single-pipeline Reels automation, kept for its manual workflows |

## How it works

- **Dashboard and API.** The browser signs in with Supabase Auth. Every API call
  carries that bearer token and is checked against `HT_STUDIO_ALLOWED_USER_IDS`.
  Platform tokens are encrypted at rest and never leave the server.
- **Publish Now.** The panel under the editor publishes what the editor holds:
  each platform's own text and type and the selected media file.
  `POST /api/v1/studio/publish-now` publishes to the selected platforms inside one
  request. It requires `confirm_live: true`, and each request carries an
  idempotency key that is recorded permanently, so a retry returns the recorded
  result instead of publishing twice.
- **Scheduled publishing.** Drafts go through preflight, approval and a dry run.
  `.github/workflows/ht-studio-automation.yml` runs `python -m workers.runner`
  on a schedule from the default branch; a schedule is disabled, `dry_run` and
  manually approved until the owner changes it in the dashboard. GitHub delivers
  scheduled runs late, often by hours, so a slot is handled by the first run that
  reaches it on the same day within the catch-up time (the repository variable
  `HT_STUDIO_CATCH_UP_MINUTES`, 25 to 360, default 360), once per schedule. This
  needs the migration `20261223000100_studio_schedule_catch_up.sql`.
- **Slots on time.** With the migration `20261224000100_studio_scheduler_ticks.sql`
  the database does the timing for publish slots: `pg_cron` checks every minute
  whether one is due and `pg_net` wakes the web service, which runs the slot with
  the same worker code. The GitHub workflow stays as a second, slower path. See
  `docs/SCHEDULER_TICKS.md` for turning it on, off, and reading its log.
- **Growth analytics.** `GET /api/v1/analytics/growth?days=7|28|90` reads YouTube's
  own reports for the connected channel when the screen is opened and stores
  nothing: channel totals, and per video the views, new subscribers and new
  subscribers per 1,000 views (shown only from 100 views up; a ranking needs three
  such videos). Facebook and Instagram report only whether their insights
  permission is granted; their numbers are not built yet.
- **Generators.** `workers/generators/` prepares Facebook news posts from a fixed
  news source and Instagram Reels from built-in scripts, free stock footage and
  generated narration. Generated items are drafts until they are approved.

## Run locally

```bash
pip install -r requirements.txt
uvicorn control_api.main:app --host 127.0.0.1 --port 8000
```

Server settings are listed in `docs/CONTROL_API_BOOTSTRAP.md` and
`docs/HT_STUDIO_OAUTH_SETUP.md`. Do not put secrets in source files.

## Tests

```bash
python -m unittest discover -s tests
```

Node.js is used for the dashboard runtime tests; they are skipped when it is not installed.

## Deployment

- The web service runs `uvicorn control_api.main:app --host 0.0.0.0 --port $PORT`
  after `pip install -r requirements.txt`. Python is pinned in `.python-version`
  and dependencies are pinned in `requirements.txt`.
- The dashboard loads no script from an outside host; third-party browser
  libraries are vendored in `control_api/static/vendor/`.
- Apply files in `supabase/migrations/` deliberately and take a database backup
  first. `20261221000100_studio_ai_programs_foundation.sql` is not applied yet.
- GitHub runs scheduled workflows from the default branch only, and may delay or
  skip runs; publish slots are on time only while the database tick job is running
  (`docs/SCHEDULER_TICKS.md`).
