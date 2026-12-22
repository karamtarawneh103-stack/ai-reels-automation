# HT STUDIO OAuth deployment setup

The control API connects YouTube, a Facebook Page and an Instagram Professional account through OAuth. Connecting or verifying an account never publishes or modifies content; publishing is a separate, owner-confirmed action.

## Render environment

Keep all secrets in the Render service environment, never in the browser or Git:

- `SUPABASE_URL=https://tegpimletlqpubxkzqap.supabase.co`
- `SUPABASE_SERVICE_KEY`: the server-side Supabase secret key (`sb_secret_...`), not the publishable key.
- `TOKEN_ENCRYPTION_KEY`: generate a new Fernet key locally with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Paste the output directly into Render. Do not send it in chat or commit it.
- `GOOGLE_OAUTH_CLIENT_ID`
- `GOOGLE_OAUTH_CLIENT_SECRET`
- `GOOGLE_OAUTH_REDIRECT_URI=https://ai-reels-automation-47qk.onrender.com/api/v1/oauth/youtube/callback`
- `META_OAUTH_CLIENT_ID`
- `META_OAUTH_CLIENT_SECRET`
- `META_GRAPH_VERSION=v27.0`
- `META_FACEBOOK_OAUTH_REDIRECT_URI=https://ai-reels-automation-47qk.onrender.com/api/v1/oauth/facebook/callback`
- `META_INSTAGRAM_OAUTH_REDIRECT_URI=https://ai-reels-automation-47qk.onrender.com/api/v1/oauth/instagram/callback`
- `META_INSTAGRAM_CONFIG_ID`: the numeric Configuration ID shown under Instagram API (Unified Login) in Meta. For this app: `1469575472040483`.

Keep the existing `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` settings. Never set a service-role or `sb_secret` key in the dashboard HTML.

## Google / YouTube

1. Create or select a Google Cloud project.
2. Enable **YouTube Data API v3**.
3. Configure the OAuth consent screen and add the account used for testing as a test user if the app is in Testing.
4. Create an OAuth client of type **Web application**.
5. Add the exact YouTube callback URL above to **Authorized redirect URIs**.
6. Copy the client ID and client secret into the two Google Render variables.

The app requests `youtube.readonly`, `youtube.upload` and `yt-analytics.readonly` (see `PROVIDER_SCOPES` in `control_api/oauth_providers.py`).

## Meta / Facebook Pages / Instagram

1. Create or select a Meta developer app and add the Facebook Login product.
2. Configure the OAuth redirect allowlist with both exact Meta callback URLs above.
3. Add the Instagram Graph API product/use case and ensure the app can request `pages_show_list`, `pages_read_engagement`, and `instagram_basic`.
4. Copy the Meta App ID and App Secret into the Meta Render variables.
5. For Instagram Unified Login, set `META_INSTAGRAM_CONFIG_ID=1469575472040483` in Render. The Instagram authorization URL uses this configuration ID; Meta's configuration supplies the selected permissions.
5. Keep the Graph API version at `v27.0` unless the Meta app dashboard requires a different currently supported version.

In Development mode, only app administrators, developers, and approved testers can authorize. Access for other users may require Live mode and Meta App Review / Advanced Access for the requested permissions.

## After setting variables

1. Save the Render environment changes and deploy the current feature branch.
2. Open the HT STUDIO dashboard and sign in.
3. Use **ربط القناة**, **ربط الصفحة**, or **ربط الحساب**.
4. Complete the provider consent screen. The dashboard should return and show the real account if verification succeeds.

OAuth state is single-use and short-lived. Tokens are encrypted server-side before storage. Only account identity/status fields are returned to the browser. Reconnecting YouTube preserves an existing refresh token if Google does not issue a new one.

If a provider is not configured, the corresponding button reports that the server-side OAuth configuration is incomplete. Do not paste client secrets, Supabase secret keys, encryption keys, or access tokens into chat.
