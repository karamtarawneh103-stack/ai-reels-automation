# Legacy single-pipeline Reels automation

These modules are the first version of the project: one script generated a Reel,
another published it to Instagram and YouTube, with e-mail notifications. They
were superseded by HT STUDIO (`control_api/` and `workers/`), which is what the
dashboard and the scheduled automation run today.

Nothing in `control_api/` or `workers/` imports from this folder.

| File | Role |
| --- | --- |
| `ai_content_generator.py` | Script, voice-over and video assembly for one Reel |
| `video_source_manager.py`, `video_generation_manager.py` | Stock and AI video sources |
| `pipeline.py` | Instagram Reels publishing with token handling |
| `recovery_manager.py` | Token recovery for the publishing pipeline |
| `youtube_publisher.py` | YouTube upload of the same Reel |
| `email_notifier.py` | Result e-mails |

Workflows that still call these files run them from the repository root, for
example `python legacy/pipeline.py`: `generate-reels.yml` (disabled in the
repository settings), `publish.yml` and `agnes-single-video-test.yml` (manual
runs only), and the syntax check in `validate.yml`.

Remove this folder, those workflows and their tests together once the old
pipeline is no longer needed.

---

# Original documentation (AI Reels Automation)

The text below is the project README from before HT STUDIO. File names refer to the modules in this folder.

A zero-billing automated short-video pipeline for Arabic educational and technology content. The existing publisher currently supports Instagram Reels and YouTube Shorts; Facebook Pages integration is planned in HT STUDIO CONTROL and is not implemented yet.

## Zero-billing design

- **No Google Flow, Google Vids automation, Veo, Gemini video API, or paid video-generation API.**
- Scripts always use the built-in offline Arabic content templates. The generator does not call Gemini or any metered text-generation API, even if a Gemini key exists in repository settings.
- Visuals come from free stock footage. The default source is Wikimedia Commons with license checks; optional Pixabay and Pexels keys can enable their free API tiers. The pipeline rejects unsupported licenses and records attribution.
- Edge TTS creates Arabic narration; FFmpeg renders portrait H.264 video with overlays, transitions, and locally synthesized background music.
- Supabase stores the finished MP4 and content metadata.
- Instagram Graph API and YouTube Data API publish the same generated video independently. YouTube upload uses OAuth refresh credentials; the API has a published default quota and does not require enabling Cloud Billing for ordinary Data API use.

Free external services can change their quotas or terms. The project does not enable billing, add a payment method, or automatically fall back to a paid provider.

## Video workflow

1. Choose a content pillar and produce an Arabic script with diacritics using the local offline templates.
2. Generate Arabic narration.
3. Find five relevant stock clips from Wikimedia Commons (or optional Pixabay/Pexels sources), validate duration and reuse license, and save attribution metadata.
4. Render a 9:16 1080×1920 video with FFmpeg.
5. Upload the MP4 to Supabase Storage and create a content record.
6. Publish independently to Instagram and YouTube. Each platform has its own `platform_publications` record so a failure on one platform does not block the other.

The generated narration is 25–60 seconds, portrait 9:16, and therefore fits YouTube Shorts eligibility when the final file remains under three minutes. YouTube may classify qualifying square or vertical uploads as Shorts.

## GitHub Actions

- Generation: `.github/workflows/generate-reels.yml` (daily at 07:00, 13:00, and 19:00 Jordan time, plus manual dispatch; each slot selects its assigned content pillar). The workflow is currently disabled in the repository settings.
- Publishing: `.github/workflows/publish.yml` (manual `workflow_dispatch` only; scheduled publishing is disabled). A manual run can publish real content, so do not run it as a connection test.
- Python validation and unit tests run through `.github/workflows/validate.yml`.

The generation workflow still has scheduled runs at 07:00, 13:00, and 19:00 Jordan time. Do not run or rely on those scheduled runs until the current provider cost/credit status has been confirmed. The publisher uses per-platform database claims and will not blindly retry ambiguous uploads.

## Required repository secrets

Existing generation/storage/Instagram configuration:

- `SUPABASE_URL`
- `SUPABASE_SERVICE_KEY`
- `IG_USER_ID`
- `IG_INITIAL_TOKEN`
- `INSTAGRAM_APP_ID`
- `INSTAGRAM_APP_SECRET`
- `TOKEN_ENCRYPTION_KEY`

Optional free stock provider keys:

- `PIXABAY_API_KEY`
- `PEXELS_API_KEY`

YouTube publishing (one-time OAuth authorization required):

- `YOUTUBE_CLIENT_ID`
- `YOUTUBE_CLIENT_SECRET`
- `YOUTUBE_REFRESH_TOKEN`

The YouTube OAuth app must request the `https://www.googleapis.com/auth/youtube.upload` scope and offline access. For a personal channel, prefer Google's **Personal** OAuth app audience mode where available; Google says Personal-mode apps are not subject to the seven-day testing-token expiry. Store the returned refresh token only as a GitHub Actions secret. Never commit credentials or paste them into source files. If these three YouTube secrets are absent, the YouTube step safely skips without affecting Instagram.

## YouTube setup

1. Create or select a Google Cloud project.
2. Enable **YouTube Data API v3**. Do not enable Cloud Billing and do not attach a payment method.
3. Configure the OAuth consent screen and create an OAuth client.
4. Authorize the YouTube channel once with the `youtube.upload` scope and offline access; obtain a refresh token.
5. Add the three YouTube secrets listed above to the repository.
6. Run the publishing workflow. The publisher uploads as public, with a title and description from the generated content, and records the YouTube video URL in `platform_publications`.

Google OAuth refresh tokens can be revoked or expire under Google's policies (for example, OAuth apps left in Testing mode may have short-lived refresh tokens). A reauthorization may occasionally be required; this is an account authorization constraint, not a paid API requirement.

## Technical details

- Python 3.11, requests, Supabase Python client, Edge TTS, Pillow, FFmpeg.
- Wikimedia Commons retrieval accepts public domain, CC0, and supported CC BY licenses. Attribution is included in the description/caption.
- Pixabay/Pexels API keys are optional. Without them, Wikimedia Commons is the default source.
- The video generator has no Flow branch; the GitHub workflow does not restore or use Google browser sessions.
- YouTube uploads use resumable upload and a separate publication state. If the result of an upload request is ambiguous, the record remains `PUBLISHING` to prevent duplicate uploads.

## Local validation

```bash
python -m pip install -r requirements.txt
python -m py_compile ai_content_generator.py pipeline.py youtube_publisher.py video_source_manager.py
python -m unittest discover -s tests -v
```
