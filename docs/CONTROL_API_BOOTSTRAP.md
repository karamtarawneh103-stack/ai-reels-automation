# HT STUDIO CONTROL API — Bootstrap and operation

## Current endpoints

- `GET /health`: public liveness endpoint; returns no configuration or credentials.
- `GET /` and `/static/*`: the dashboard and its assets.
- Accounts: `GET /api/v1/connections`, `DELETE /api/v1/connections/{connection_id}`, `POST /api/v1/accounts/{platform}/verify` (read-only check), `POST /api/v1/oauth/{platform}/start` and `GET /api/v1/oauth/{platform}/callback`.
- Read-only account data: `GET /api/v1/platform-stats`, `GET /api/v1/youtube/channel`, `GET /api/v1/content`, `GET /api/v1/analytics/growth`.
- Studio drafts and checks: `GET /api/v1/studio/capabilities`, `POST /api/v1/studio/preflight`, `POST /api/v1/studio/dry-run`, `GET|POST /api/v1/studio/drafts`, `DELETE /api/v1/studio/drafts/{draft_id}`.
- Approvals and audit: `GET /api/v1/studio/approvals`, `POST /api/v1/studio/drafts/{draft_id}/approval`, `POST /api/v1/studio/approvals/{approval_id}/decision`, `POST /api/v1/studio/approvals/{approval_id}/dry-run`, `GET /api/v1/studio/workflow-state`, `GET /api/v1/studio/workflow-events`.
- Automation: `GET /api/v1/studio/automation-schedules`, `PUT /api/v1/studio/automation-schedules/{target_key}`, `POST /api/v1/studio/automation-schedules/emergency-stop`, `GET /api/v1/studio/publish-jobs`.
- Media library: `GET /api/v1/studio/media`, `POST /api/v1/studio/media/upload-url`, `POST /api/v1/studio/media/{asset_id}/complete`, `GET /api/v1/studio/media/{asset_id}/download-url`, `DELETE /api/v1/studio/media/{asset_id}`.
- Live publishing: `POST /api/v1/studio/publish-now`. Requires `confirm_live: true`; accepts an `idempotency_key`; failures carry a machine-readable `X-HT-Error-Code` header. Optional per-platform fields, each falling back to `caption`: `youtube_description`, `facebook_message`, `instagram_caption`; plus `youtube_tags` (list) and `facebook_link_url` (HTTPS, text posts only). They are validated before the request is recorded.
- Media measurements: when an upload is completed the server reads the file's duration and display dimensions through range requests (the video's `moov` box or the image header only) and stores them in `studio_media_assets.metadata.properties`. `GET /api/v1/studio/media` returns `width`, `height`, `duration_sec` and `aspect_ratio`; `POST /api/v1/studio/media/{id}/properties` measures a file uploaded before this existed. Draft saves, preflight and dry runs replace the browser's media type, size, duration and proportions with the stored file's; stored drafts are never rewritten.
- API documentation: disabled by default. Set `HT_STUDIO_ENABLE_API_DOCS=1` on a private or local deployment to serve `/api/docs` and `/openapi.json`; leave it unset in production so the route map is not public.

All `/api/v1` operations require a verified Supabase Auth bearer token and an explicit owner allowlist match. OAuth callbacks are bound to a single-use owner/provider/redirect-URI state. The Studio dry run does not publish or call any platform. Live publishing happens only through Publish Now, or through a schedule the owner has enabled in live mode with a recorded approval.

## Run locally

```bash
uvicorn control_api.main:app --host 127.0.0.1 --port 8000
curl http://127.0.0.1:8000/health
```

Protected connection listing requires an access token issued by this project's Supabase Auth:

```bash
curl -H "Authorization: Bearer YOUR_SUPABASE_ACCESS_TOKEN" \
  http://127.0.0.1:8000/api/v1/connections
```

Do not paste access tokens into issues, logs, source control, or chat.

## Server configuration

Required server-only settings:
- `SUPABASE_URL`
- `SUPABASE_SERVICE_KEY` (or `SUPABASE_SERVICE_ROLE_KEY`)
- `META_GRAPH_VERSION`: the Meta Graph API version (for example `v27.0`) used by every control-API call to Meta: OAuth, verification, statistics, the content library and Publish Now. There is no built-in fallback; a missing or malformed value fails closed.
- `HT_STUDIO_ALLOWED_USER_IDS`: comma-separated UUID allowlist. Configure only the owner's Supabase Auth user ID for a single-owner deployment. Missing, empty, or malformed values fail closed (503); authenticated users not on the allowlist receive 403.

Token encryption:
- `TOKEN_ENCRYPTION_KEY`: primary Fernet key.
- `TOKEN_ENCRYPTION_FALLBACK_KEYS`: optional comma-separated old Fernet keys during rotation.

Generate a key using Python's `Fernet.generate_key()`. Store it in the deployment secret manager, not in Git, frontend environment variables, or Supabase metadata. Losing every configured key makes stored ciphertext unrecoverable.

During key rotation, configure the new primary key and previous key(s) as fallbacks. Re-encrypt stored tokens with the vault's rotation method, verify the new ciphertext, then remove old fallback keys only after all records have been rotated and backed up.

## Security model

- The service-role key is used only server-side.
- Every protected API request must carry a valid Supabase Auth bearer token and match `HT_STUDIO_ALLOWED_USER_IDS`; client-supplied owner IDs are never trusted.
- Owner ID is derived from the verified Supabase Auth user, never from client input.
- The connections query explicitly filters by owner ID because service role bypasses RLS.
- OAuth callbacks verify the stored state owner against the same allowlist before consuming state or exchanging an authorization code.
- Public signup may still exist at the Supabase Auth layer; non-allowlisted accounts cannot access protected HT STUDIO API routes.
- Connection responses exclude encrypted tokens and arbitrary metadata.
- The token vault encrypts tokens with Fernet and supports staged key rotation.
- Never log tokens, ciphertext, encryption keys, authorization headers, or provider secrets.

The existing Instagram publishing pipeline has its own token manager and encryption setting. This vault is a foundation for new unified connection flows; it does not silently migrate or replace existing Instagram credential handling. The existing YouTube publisher refreshes its OAuth token from server-side environment secrets.

## Operating notes

- Run publishing or generation workflows only on purpose; a connection check never needs them.
- The server uses one shared Supabase client per process, always with the service key and an explicit bearer token per call.
- Blocking database reads are kept off the event loop; keep new read endpoints as plain `def` handlers or run their queries in the threadpool.
