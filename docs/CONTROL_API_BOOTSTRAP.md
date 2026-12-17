# HT STUDIO CONTROL API — Bootstrap

## Scope of this commit

This adds an isolated FastAPI application and a liveness endpoint only.

- No OAuth flow is implemented.
- No Supabase client or service-role key is loaded.
- No platform tokens are read, written, or returned.
- No publish, schedule, comment, message, or account-modification endpoint exists.
- No existing Instagram or YouTube publisher is changed.
- Facebook Pages publishing is not implemented by this commit.

## Run locally

Install the repository requirements, then run:

```bash
uvicorn control_api.main:app --host 127.0.0.1 --port 8000
```

Check liveness:

```bash
curl http://127.0.0.1:8000/health
```

Open the generated API documentation at `/api/docs`.

## Before adding authenticated endpoints

1. Select and document the Supabase Auth JWT verification strategy.
2. Verify the caller's identity server-side on every protected request.
3. Derive the owner ID from the verified JWT; never trust an owner ID from request JSON.
4. Keep service-role credentials exclusively on the server and use owner-scoped database operations.
5. Encrypt platform tokens at rest and never log token values.
6. Add tests for unauthenticated access, cross-user isolation, token secrecy, and authorization failures.
7. Keep all platform actions disabled until explicit user confirmation and platform-specific preflight checks are implemented.

This scaffold is not a deployed service and does not indicate that any social account is connected.
