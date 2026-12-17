# AI Reels Automation

An automated pipeline that creates short-form, Arabic-language technology videos and publishes them as Instagram Reels.

The project uses AI-assisted script generation, Arabic text-to-speech, programmatically generated motion graphics, an original ambient music bed, cloud storage, and the Instagram Graph API. It is designed to run from GitHub Actions with credentials stored as GitHub Actions secrets.

## How it works

1. **Generate a script** – Gemini creates an educational Reel concept, narration in Modern Standard Arabic, an Arabic caption, and five English-language visual scene descriptions.
2. **Validate the content** – the generator checks the response structure and verifies that the Arabic narration contains a substantial amount of tashkeel (diacritics). If Gemini returns malformed JSON, it retries generation once and reports useful diagnostics if the response remains invalid.
3. **Create the voice-over** – Edge TTS reads the Arabic narration. The configured default voice is `ar-SA-HamedNeural`.
4. **Render the video** – Pillow and FFmpeg create a vertical 1080×1920 video with animated visual scenes and transitions.
5. **Add background music** – the pipeline synthesizes an original ambient electronic music track locally and mixes it beneath the narration, lowering the music while speech is present.
6. **Store the result** – the generated video and content metadata are uploaded to Supabase Storage and the project database.
7. **Publish to Instagram** – the publishing pipeline selects eligible pending content, claims publication records to avoid concurrent duplicate work, and publishes Reels through the Instagram Graph API.
8. **Notify** – GitHub Actions can send email notifications about generation and publication outcomes.

Each generated Reel includes a call to follow the account and a short invitation to contact the account by Instagram direct message for video-production work. On-screen scene copy is kept in English; narration and captions are Arabic.

## Technology

- Python 3.11
- Google Gemini API – script and scene generation
- Edge TTS – Arabic narration
- Pillow – visual scene rendering
- FFmpeg – video assembly, transitions, and audio mixing
- Supabase – database records and video storage
- Instagram Graph API – Reel publication
- GitHub Actions – scheduled and manual automation

## Repository layout

| Path | Purpose |
| --- | --- |
| `ai_content_generator.py` | Generates scripts, narration, music, and final AI Reels; uploads content to Supabase. |
| `video_generator.py` | Creates and uploads a technical test Reel when requested. |
| `pipeline.py` | Selects eligible content and publishes it to Instagram. |
| `recovery_manager.py` | Manages Instagram access-token validation and recovery safeguards. |
| `email_notifier.py` | Sends workflow notifications by email. |
| `.github/workflows/publish.yml` | Scheduled and manually triggered generation/publication workflow. |
| `requirements.txt` | Python dependencies. |

## Automation

The GitHub Actions workflow is configured to run on a schedule:

```yaml
cron: "0 6,12,18 * * *"
```

GitHub Actions interprets this schedule in UTC. It corresponds to 09:00, 15:00, and 21:00 in Jordan while Jordan is UTC+3. GitHub may delay scheduled workflow starts during periods of high load.

The workflow can also be started manually from **GitHub → Actions → Auto Publish AI Reels → Run workflow**:

- `generate_test_reel` – generate and upload a technical test Reel.
- `generate_ai_reel` – generate an AI Reel and pass it to the Instagram publishing pipeline.

The scheduled run generates an AI Reel and invokes the publishing pipeline automatically.

## Configuration

Add the following values under **GitHub repository → Settings → Secrets and variables → Actions → Repository secrets**. Never commit credentials or paste them into source files.

| Secret | Purpose |
| --- | --- |
| `GEMINI_API_KEY` | Gemini API access. |
| `SUPABASE_URL` | Supabase project URL. |
| `SUPABASE_SERVICE_KEY` | Supabase service-role key used by the automation. Keep it private. |
| `IG_USER_ID` | Instagram professional account ID used by the Graph API. |
| `IG_INITIAL_TOKEN` | Initial Instagram/Meta access token used by token recovery. |
| `INSTAGRAM_APP_ID` | Meta application ID. |
| `INSTAGRAM_APP_SECRET` | Meta application secret. |
| `TOKEN_ENCRYPTION_KEY` | Key used to protect stored token data. |
| `SMTP_HOST` | SMTP server hostname for notifications. |
| `SMTP_PORT` | SMTP server port (defaults to `587` in the workflow). |
| `SMTP_USERNAME` | SMTP account username. |
| `SMTP_PASSWORD` | SMTP account password or app password. |

The workflow currently sets the notification recipient through its `EMAIL_TO` environment variable. Review that value in `.github/workflows/publish.yml` if the recipient needs to change.

### Runtime settings

The workflow currently configures:

- `GEMINI_MODEL=gemini-3.8-flash`
- `ARABIC_TTS_VOICE=ar-SA-HamedNeural`
- Python 3.11
- FFmpeg and DejaVu fonts on the Ubuntu runner

The model and TTS voice can be changed in the workflow environment configuration.

## Local development

Use Python 3.11. Install FFmpeg separately and make sure the `ffmpeg` executable is available on your PATH.

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m py_compile ai_content_generator.py pipeline.py recovery_manager.py email_notifier.py
```

Set the required environment variables in your local environment before running a workflow script. Do not commit a local `.env` file containing real credentials.

## Operational notes

- Instagram publication requires an eligible Instagram professional account, a correctly configured Meta app, valid access-token permissions, and an accessible video URL.
- Supabase must have the expected `content_history` and `platform_publications` tables and a `reels` Storage bucket configured for the application's access pattern.
- The publisher tracks publication state and skips records already marked as published. Failed or in-progress records are not blindly republished.
- Tashkeel validation is a programmatic completeness check; it cannot guarantee that every generated Arabic diacritic is linguistically perfect. Review generated narration when pronunciation accuracy is critical.
- The music is synthesized by the application rather than downloaded from a commercial music library. It is an understated background bed, not a licensed popular song.
- A successful syntax check does not prove that a complete render or live Instagram publication will succeed. Check the relevant GitHub Actions run logs and Supabase publication record when diagnosing a run.

## License

No license is specified yet. Unless a license is added to this repository, the source code remains subject to the repository owner's rights and the default copyright rules.
