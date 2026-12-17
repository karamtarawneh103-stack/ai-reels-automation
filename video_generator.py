import hashlib
import json
import logging
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urljoin

from supabase import create_client


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("video_generator")

WIDTH = 1080
HEIGHT = 1920
FPS = 30
DURATION = 12
BUCKET = "reels"


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def find_font() -> str:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    raise RuntimeError("A supported TrueType font was not found on the runner.")


def render_test_video(output_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("FFmpeg and ffprobe must be installed on the runner.")

    font = find_font().replace("\\", "/").replace(":", r"\:")
    filters = (
        "drawbox=x=44:y=160:w=992:h=1600:color=0x172A46@0.92:t=fill,"
        "drawbox=x='110+70*sin(t*1.4)':y=390:w=260:h=18:color=0x2DD4BF:t=fill,"
        f"drawtext=fontfile='{font}':text='AI REELS':fontcolor=white:"
        "fontsize=116:x=(w-text_w)/2:y=570,"
        f"drawtext=fontfile='{font}':text='AUTOMATED TEST':fontcolor=0x2DD4BF:"
        "fontsize=56:x=(w-text_w)/2:y=760,"
        f"drawtext=fontfile='{font}':text='VIDEO GENERATED':fontcolor=white:"
        "fontsize=64:x=(w-text_w)/2:y=1020,"
        f"drawtext=fontfile='{font}':text='READY TO PUBLISH':fontcolor=white:"
        "fontsize=54:x=(w-text_w)/2:y=1140,"
        "drawbox=x=160:y=1340:w=760:h=3:color=white@0.35:t=fill,"
        f"drawtext=fontfile='{font}':text='12 SECOND TEST REEL':fontcolor=white:"
        "fontsize=40:x=(w-text_w)/2:y=1430,"
        f"drawtext=fontfile='{font}':text='INSTAGRAM GRAPH API':fontcolor=0x2DD4BF:"
        "fontsize=36:x=(w-text_w)/2:y=1530,"
        "fade=t=in:st=0:d=0.5,fade=t=out:st=11.5:d=0.5"
    )

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-f", "lavfi",
        "-i", f"color=c=0x0B1020:s={WIDTH}x{HEIGHT}:r={FPS}:d={DURATION}",
        "-f", "lavfi",
        "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-vf", filters,
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-t", str(DURATION),
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "22",
        "-pix_fmt", "yuv420p",
        "-r", str(FPS),
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "44100",
        "-movflags", "+faststart",
        str(output_path),
    ]

    subprocess.run(command, check=True, capture_output=True, text=True)

    if not output_path.is_file() or output_path.stat().st_size < 20_000:
        raise RuntimeError("Rendered MP4 is missing or unexpectedly small.")

    probe = subprocess.run(
        [
            ffprobe,
            "-v", "error",
            "-show_entries", "stream=codec_type,codec_name,width,height",
            "-show_entries", "format=duration",
            "-of", "json",
            str(output_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    metadata = json.loads(probe.stdout)
    video_stream = next(
        (stream for stream in metadata.get("streams", [])
         if stream.get("codec_type") == "video"),
        None,
    )
    audio_stream = next(
        (stream for stream in metadata.get("streams", [])
         if stream.get("codec_type") == "audio"),
        None,
    )
    duration = float(metadata.get("format", {}).get("duration", 0))

    if not video_stream:
        raise RuntimeError("MP4 validation failed: no video stream was found.")
    if video_stream.get("codec_name") != "h264":
        raise RuntimeError("MP4 validation failed: video codec is not H.264.")
    if video_stream.get("width") != WIDTH or video_stream.get("height") != HEIGHT:
        raise RuntimeError("MP4 validation failed: unexpected video dimensions.")
    if not audio_stream or audio_stream.get("codec_name") != "aac":
        raise RuntimeError("MP4 validation failed: AAC audio stream is missing.")
    if not 10 <= duration <= 13:
        raise RuntimeError(f"MP4 validation failed: unexpected duration {duration}.")

    logger.info(
        "Video validated: %sx%s, %.2fs, H.264/AAC, %.1f KB.",
        WIDTH,
        HEIGHT,
        duration,
        output_path.stat().st_size / 1024,
    )


def ensure_private_bucket(supabase) -> None:
    storage = supabase.storage
    try:
        storage.get_bucket(BUCKET)
        return
    except Exception:
        pass

    try:
        storage.create_bucket(BUCKET, options={"public": False})
        logger.info("Created private Supabase Storage bucket '%s'.", BUCKET)
    except Exception as create_error:
        try:
            storage.get_bucket(BUCKET)
        except Exception as verify_error:
            raise RuntimeError(
                "Supabase Storage bucket 'reels' is unavailable. "
                "Create a private bucket named 'reels' or verify service-role access."
            ) from verify_error
        logger.info("Supabase Storage bucket '%s' already exists.", BUCKET)


def upload_and_register(supabase, video_path: Path) -> str:
    job_id = f"test-reel-{uuid.uuid4().hex}"
    object_path = f"test/{job_id}.mp4"

    ensure_private_bucket(supabase)

    with video_path.open("rb") as video_file:
        supabase.storage.from_(BUCKET).upload(
            object_path,
            video_file.read(),
            file_options={
                "content-type": "video/mp4",
                "cache-control": "3600",
                "upsert": "false",
            },
        )

    signed_result = supabase.storage.from_(BUCKET).create_signed_url(
        object_path,
        7 * 24 * 60 * 60,
    )
    signed_url = (
        signed_result.get("signedURL")
        or signed_result.get("signedUrl")
        or signed_result.get("signed_url")
    )
    if not signed_url:
        raise RuntimeError("Supabase did not return a signed video URL.")

    video_url = (
        signed_url
        if signed_url.startswith(("https://", "http://"))
        else urljoin(required_env("SUPABASE_URL").rstrip("/") + "/", signed_url.lstrip("/"))
    )
    if not video_url.startswith("https://"):
        raise RuntimeError("The generated video URL must use HTTPS.")

    script_text = (
        "Automated test Reel validating MP4 rendering, Supabase Storage upload, "
        "and Instagram Graph API publishing. This is a temporary technical test."
    )
    script_hash = hashlib.sha256(
        f"{job_id}:{script_text}".encode("utf-8")
    ).hexdigest()

    record = {
        "job_id": job_id,
        "category": "system_test",
        "topic": "Automated Instagram Reels publishing test",
        "angle": "Video rendering and publishing pipeline validation",
        "script_text": script_text,
        "script_hash": script_hash,
        "ig_caption": (
            "اختبار تقني لنظام النشر الآلي عبر Instagram Reels. "
            "هذا مقطع تجريبي للتحقق من سلامة إنشاء الفيديو ورفعه ونشره."
        ),
        "yt_title": "Automated Reels Publishing Test",
        "yt_description": "Temporary technical test of the automated video pipeline.",
        "final_video_url": video_url,
    }

    try:
        inserted = supabase.table("content_history").insert(record).execute()
        if not inserted.data:
            raise RuntimeError("Supabase did not confirm the content_history insert.")
    except Exception:
        try:
            supabase.storage.from_(BUCKET).remove([object_path])
        except Exception:
            logger.exception("Could not clean up the uploaded test video after DB failure.")
        raise

    output_file = os.getenv("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a", encoding="utf-8") as handle:
            handle.write(f"job_id={job_id}\n")

    logger.info("Test Reel uploaded and registered. job_id=%s", job_id)
    logger.info("Signed video URL created with a seven-day lifetime.")
    return job_id


def main() -> None:
    supabase = create_client(
        required_env("SUPABASE_URL"),
        required_env("SUPABASE_SERVICE_KEY"),
    )
    output_path = Path("test_reel.mp4")
    render_test_video(output_path)
    job_id = upload_and_register(supabase, output_path)
    logger.info("VIDEO_GENERATION_RESULT=SUCCESS job_id=%s", job_id)


if __name__ == "__main__":
    main()
