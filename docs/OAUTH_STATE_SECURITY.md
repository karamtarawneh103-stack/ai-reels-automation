# OAuth state security foundation

The backend creates a cryptographically random state value for each authorization attempt and persists only its SHA-256 digest in `public.oauth_states`. Each record is bound to the verified Supabase Auth owner, one supported provider, and the exact server-configured callback URI. State lifetime is limited to 60–900 seconds (default 600 seconds).

Callback consumption is a conditional database UPDATE requiring the digest, owner, provider, callback URI, unexpired timestamp, and `consumed_at IS NULL`. This makes consumption single-use under concurrent callback attempts. The table has RLS enabled, no browser-role grants, and service-role-only access.

This is infrastructure only: provider authorization URLs, code exchange, provider secrets, callback routes, and token persistence are intentionally not enabled until the corresponding provider client IDs/secrets and exact redirect URIs are configured server-side. No credentials or tokens are present in this change.
