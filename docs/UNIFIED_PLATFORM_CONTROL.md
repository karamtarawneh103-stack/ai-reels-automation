# HT STUDIO CONTROL — unified three-platform integration

> Historical design note. It was written before publishing was implemented and describes the plan phase by phase. For what the system does today, see `README.md` and `docs/CONTROL_API_BOOTSTRAP.md`.

## Scope

This phase covers exactly:
- YouTube
- Facebook Pages
- Instagram Professional accounts

Threads is intentionally out of scope.

## Existing assets

- Existing Meta developer app: **AI Reels Publisher** (App ID: `2376040256519845`).
- The Facebook Page and Instagram Professional account are already configured in Meta. Do not create another app or repeat those setup steps.
- Existing Instagram publishing code and token manager are in the repository.
- Existing YouTube publishing code uses Google OAuth credentials supplied through GitHub Actions secrets.
- The existing automation uses Supabase's server-side service role. Never expose that key to a browser or frontend.

Existing credentials do not prove that tokens are valid or that every permission is granted. Validate account identity and granted scopes using read-only API calls before enabling a new publishing path. Never print tokens or secrets.

## Implemented foundation

- FastAPI application in `control_api/main.py`.
- `GET /health`: liveness only; returns no configuration or credentials.
- `GET /api/v1/connections`: requires a Supabase Auth bearer access token, validates it against Supabase Auth, and filters connection rows by the verified user's ID.
- Connection responses deliberately exclude token ciphertext and arbitrary metadata.
- No OAuth callback, token-writing endpoint, publishing endpoint, or analytics endpoint is exposed yet.
- Server-side Fernet token vault supports staged key rotation; it is not yet wired to OAuth persistence.
- Automated tests cover missing/invalid authentication, backend configuration errors, owner filtering, safe response fields, token encryption, and key rotation.

The connections endpoint uses the service role only on the server. Because service role bypasses RLS, every query must include an explicit owner filter derived from the validated Auth user. Never accept an owner ID from request JSON, query parameters, or headers.

## Database state

Migration `202612170001_unified_platform_connections` has been applied to the configured Supabase project.

It:
- Creates `public.platform_connections` for YouTube, Facebook, and Instagram.
- Requires `owner_user_id` to reference `auth.users(id)`.
- Stores access and refresh token ciphertext fields only; encryption keys must remain outside Supabase and Git.
- Adds nullable ownership attribution to legacy content and publication rows. Existing rows remain unattributed until ownership is verified.
- Adds connection references and platform metadata to publication records.
- Enables RLS and revokes browser-role table privileges on credential and automation tables while retaining server-side service-role access.

RLS is enabled with no client-facing policies by design. Supabase's security linter reports informational `rls_enabled_no_policy` findings for these tables; browser roles also have no table grants. Do not add permissive policies to silence the informational warning.

The existing Instagram credential row has a populated encrypted-token field and no populated legacy plaintext-token field. Token contents were not retrieved or logged.

## OAuth and connection verification

### Meta: Facebook Page and Instagram

Use the existing **AI Reels Publisher** app and its configured assets. Do not create a second Meta app.

Next:
1. Implement read-only verification of Facebook Page identity and Instagram Professional account identity.
2. Verify granted scopes independently for each asset.
3. Store only encrypted credentials and non-secret account metadata.
4. The read-only adapter in `control_api/provider_verification.py` uses `/me/accounts` and `/me/permissions` to discover Pages, linked Instagram Professional accounts, and granted permissions. It does not return Page access tokens.
4. Report missing permissions or app-review requirements; never attempt to bypass them.

An Instagram token does not automatically prove that Facebook Page permissions are granted.

### Google: YouTube

Use the existing YouTube OAuth configuration. The read-only adapter calls `channels.list` with `mine=true` to verify the authenticated channel. This requires an OAuth scope accepted by that endpoint; no upload scope is requested by this check. Request upload/publishing scopes only in the explicitly approved publishing phase. Encrypt refresh tokens at rest and never place them in frontend code or logs.

## Implementation order

1. Build and test authenticated backend endpoints with owner isolation.
2. Add an encrypted token vault and key rotation strategy.
3. Add read-only identity and permission verification for YouTube, Facebook Pages, and Instagram.
4. Add a unified connection-status view.
5. Add a shared content library and platform-specific publication adapters behind a human approval gate.
6. Add analytics adapters, clearly identifying unavailable metrics and missing permissions.
7. Add ownership-isolation, encryption, OAuth state/CSRF, and publication-idempotency tests.
8. Deploy only after redirect URIs, secrets, and local tests are verified.

## Safety defaults

- No automatic reconnection or reauthorization.
- No publishing during connection verification.
- Scheduled publishing remains disabled.
- Do not run paid/credit-based generation unless current zero-cost status is confirmed.
- No fabricated performance metrics or sample account data.
- Human approval is required before external publication.
- Do not promise follower growth, reach, or virality.
