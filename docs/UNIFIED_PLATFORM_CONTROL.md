# HT STUDIO CONTROL — unified three-platform integration

## Scope

This implementation covers exactly these platforms:
- YouTube
- Facebook Pages
- Instagram Professional accounts

Threads is intentionally out of scope and must not be added to this phase.

## Confirmed existing assets

- The Meta developer app already exists: **AI Reels Publisher** (App ID: `2376040256519845`).
- The user has already configured the Facebook Page and Instagram Professional account in Meta. Do not ask them to recreate the app or repeat those setup steps.
- Existing Instagram publishing code and token manager are present in the repository.
- Existing YouTube publishing code uses Google OAuth credentials supplied through GitHub Actions secrets.
- The current automation uses the Supabase server-side `service_role` key. Never expose that key to a browser or frontend.

The existence of Meta app setup and stored credentials is not proof that every requested permission is currently granted or that a token is still valid. Validate account identity and granted scopes using read-only API calls before enabling any new publishing path. Do not print tokens or secrets in logs.

## Current repository and workflow state

- Work is isolated on branch `feature/unified-four-platform-control`.
- The existing `.github/workflows/publish.yml` has manual `workflow_dispatch` only; its scheduled publishing trigger was removed.
- The existing `.github/workflows/generate-reels.yml` still has its three daily scheduled generation runs and a manual trigger. Generation may call a third-party video provider and is guarded by the repository variable `AGNES_FREE_PROMO_CONFIRMED`. Do not run it unless the user has confirmed the current account price is zero.
- Existing manual publishing workflows can still publish real content. Do not run them during connection verification.
- No changes in this branch have been merged to `main`, and no Supabase migration has been applied.

## Security and data model

The current Supabase project contains:
- `instagram_credentials`
- `content_history`
- `platform_publications`

RLS is enabled on all three tables. The catalog audit found no RLS policies on these tables, while table grants exist for `anon` and `authenticated`. With RLS enabled and no policies, those roles currently have no row access; the migration explicitly revokes their table privileges as defense in depth. The existing automation continues to use the server-side service role.

The draft migration:
- Creates `platform_connections` with an `owner_user_id` linked to `auth.users`.
- Restricts the platform set to YouTube, Facebook, and Instagram.
- Stores encrypted token ciphertext only; encryption keys remain outside Supabase and outside Git.
- Adds nullable owner attribution to historical content/publication records. Existing rows are deliberately not assigned to a user without verified ownership.
- Adds a connection reference to publication records and preserves the legacy uniqueness rule for records that do not yet have a connection.
- Revokes browser-role access to credential and automation tables while retaining service-role access.

Important implementation requirement: because the current backend uses `service_role`, which bypasses RLS, every backend endpoint must authenticate the caller and explicitly scope all reads and writes by the verified `owner_user_id`. Never trust an owner ID supplied only in a request body. New records created for the control application must have an owner ID; legacy rows may remain NULL until safely attributed.

## OAuth and connection verification

### Meta: Facebook Page and Instagram

Use the existing **AI Reels Publisher** Meta app and its already configured assets. Do not create a second Meta app.

The next code phase should:
1. Add read-only verification for the Facebook Page identity and the Instagram Professional account identity.
2. Verify the actual granted scopes for each asset separately.
3. Store only encrypted credentials and non-secret account metadata.
4. Report missing permissions or app-review requirements without attempting to bypass them.

A working Instagram publishing token must not be assumed to grant Facebook Page permissions automatically.

### Google: YouTube

Use the existing YouTube OAuth configuration. Verify the authorized channel identity and read-only analytics scopes first. Request upload/publishing scopes only for the explicitly approved publishing workflow. Keep refresh tokens encrypted at rest and never place them in frontend code or logs.

## Implementation order

1. Complete and review the database migration; do not apply it until its SQL is tested against a safe schema copy and the ownership strategy is verified.
2. Build the FastAPI backend with authentication, owner-scoped access, OAuth callbacks, and an encrypted token vault.
3. Add read-only identity/scope verification for YouTube, Facebook Pages, and Instagram.
4. Add a unified account/connection status view.
5. Add a shared content library and platform-specific publication adapters behind a human approval gate.
6. Add analytics adapters with explicit labels for unavailable metrics and permissions.
7. Add tests for ownership isolation, token encryption, OAuth state/CSRF protection, and publication idempotency.
8. Deploy only after local tests, redirect URI configuration, and secrets handling are verified.

## Safety defaults and limitations

- No account is reconnected or reauthorized automatically.
- No content is published during connection verification.
- Scheduled publishing remains disabled.
- Do not run paid/credit-based generation unless the current zero-cost status is confirmed.
- Do not promise follower growth, reach, or virality.
- Comments, messages, insights, and other features depend on platform-specific scopes, app review, and account eligibility.
- Free hosting, storage, API quotas, and CI minutes have limits.
