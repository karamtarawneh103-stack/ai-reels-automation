# AI video provider setup (zero-billing guard)

The scheduled Reel workflow now uses **Agnes Video 2.5 Flash** for actual text-to-video generation. It creates one 5-second AI clip for each scene (five clips for the technical and AI pillars; six for the services advertisement), then composes those clips into the portrait Reel.

## Important billing restriction

The provider is intentionally disabled unless both of these are present:

- GitHub Actions secret: `AGNES_API_KEY`
- GitHub Actions repository variable: `AGNES_FREE_PROMO_CONFIRMED=true`

The second setting is a deliberate safety gate. Agnes documents a standard list price of USD 0.025/second for Agnes Video 2.5 Flash, with an Angel User Trial Price of USD 0/second during its limited-time promotion. The promotion is subject to account eligibility and platform announcements. Agnes also states that Agent Plan usage is billed at list price and is not eligible for model-level trial pricing.

**Do not set the confirmation variable to true unless the Agnes account dashboard confirms that this API key is a default/free key and that Agnes Video 2.5 Flash is priced at USD 0 for that account. Do not subscribe to Agent Plan or Token Plan for this project.** If the dashboard shows any non-zero charge, leave the variable unset; the workflow will refuse to generate.

Official references:
- https://agnes-ai.com/en/docs/agnes-video-25-flash
- https://agnes-ai.com/en/docs/pricing
- https://agnes-ai.com/en/docs/faqs

## One-time account setup

1. Sign in or create a free account at https://platform.agnes-ai.com.
2. Open the developer console's API Key section and create a key. Agnes says the complete key is normally displayed only once.
3. In this GitHub repository, open **Settings → Secrets and variables → Actions → Secrets** and create a repository secret named `AGNES_API_KEY`. Paste the key there only. Never paste it into chat, source code, workflow logs, or a commit.
4. In the same GitHub page, open **Variables** and create `AGNES_FREE_PROMO_CONFIRMED` with value `true` only after verifying the zero-dollar trial price for this exact account and key. Otherwise leave it unset.

The CI workflow checks only whether these two settings are present; it never prints the API key or its value.

## Runtime behavior

- Scheduled video generation uses `VIDEO_ENGINE=agnes`; it does not silently substitute stock footage.
- The API calls use only `agnes-video-2.5-flash`, 720P, portrait 9:16, five seconds per scene, one output per request.
- Requests are paced at least 60 seconds apart to avoid exhausting request-per-minute limits.
- The generation code checks the free-promotion confirmation before sending any video request.
- If the key is missing, the confirmation is absent, or the API refuses a request, the Reel fails safely; no paid model or paid fallback is attempted.
- The licensed stock-footage path remains available only as a separately selected backup; it is not the scheduled AI-video path.

## Current activation status

The repository secret `AGNES_API_KEY` has now been added by the repository owner; the next CI run checks its presence without printing its value. `AGNES_FREE_PROMO_CONFIRMED` remains intentionally unset until the account dashboard confirms zero-dollar eligibility for this exact model and API key. No Agnes video has yet been generated and no video-generation charge or quota has been consumed.
