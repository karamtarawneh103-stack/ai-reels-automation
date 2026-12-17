# HT STUDIO CONTROL API — Bootstrap and operation

## Current endpoints

- `GET /health`: public liveness endpoint; returns no configuration or credentials.
- `GET /api/v1/connections`: requires a Supabase Auth bearer access token. The API validates it with Supabase Auth and returns only connection metadata belonging to the verified user.
- API documentation: `/api/docs`.

The API is read-only. It has no OAuth callback, token-writing endpoint, publishing, scheduling, comments, messaging, or analytics endpoints.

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

Token encryption:
- `TOKEN_ENCRYPTION_KEY`: primary Fernet key.
- `TOKEN_ENCRYPTION_FALLBACK_KEYS`: optional comma-separated old Fernet keys during rotation.

Generate a key using Python's `Fernet.generate_key()`. Store it in the deployment secret manager, not in Git, frontend environment variables, or Supabase metadata. Losing every configured key makes stored ciphertext unrecoverable.

During key rotation, configure the new primary key and previous key(s) as fallbacks. Re-encrypt stored tokens with the vault's rotation method, verify the new ciphertext, then remove old fallback keys only after all records have been rotated and backed up.

## Security model

- The service-role key is used only server-side.
- Owner ID is derived from a verified Supabase Auth user, never from client input.
- The connections query explicitly filters by owner ID because service role bypasses RLS.
- Connection responses exclude encrypted tokens and arbitrary metadata.
- The token vault encrypts tokens with Fernet and supports staged key rotation.
- Never log tokens, ciphertext, encryption keys, authorization headers, or provider secrets.

The existing Instagram publishing pipeline has its own token manager and encryption setting. This vault is a foundation for new unified connection flows; it does not silently migrate or replace existing Instagram credential handling. The existing YouTube publisher refreshes its OAuth token from server-side environment secrets.

## Still to implement

1. Read-only verification of YouTube channel identity and scopes.
2. Read-only verification of Facebook Page and Instagram Professional identity and separate permissions.
3. OAuth state/CSRF protection and callback handling with encrypted server-side credential storage.
4. Unified connection-status UI.
5. Human-approved publishing adapters and real-data analytics.

No publishing or scheduling is enabled by this API. Do not run publishing or generation workflows as part of connection verification.
