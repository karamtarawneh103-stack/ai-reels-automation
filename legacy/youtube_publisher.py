"""Publish pending short videos to YouTube using free YouTube Data API quota.

This module uses OAuth refresh-token authentication and resumable uploads.
It never configures or enables Google Cloud Billing.
"""
from __future__ import annotations

import logging
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from supabase import create_client

log = logging.getLogger("youtube_publisher")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
PENDING = "PENDING"
PUBLISHING = "PUBLISHING"
PUBLISHED = "PUBLISHED"
FAILED = "FAILED"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def get_supabase():
    return create_client(required_env("SUPABASE_URL"), required_env("SUPABASE_SERVICE_KEY"))


def refresh_access_token() -> str:
    response = requests.post(
        TOKEN_URL,
        data={
            "client_id": required_env("YOUTUBE_CLIENT_ID"),
            "client_secret": required_env("YOUTUBE_CLIENT_SECRET"),
            "refresh_token": required_env("YOUTUBE_REFRESH_TOKEN"),
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if not response.ok:
        raise RuntimeError(f"YouTube OAuth token refresh failed: HTTP {response.status_code}")
    token = response.json().get("access_token")
    if not token:
        raise RuntimeError("Google OAuth response did not contain an access token.")
    return token


def fetch_pending_content(supabase) -> list[dict]:
    query = (
        supabase.table("content_history")
        .select("id,job_id,category,topic,yt_title,yt_description,ig_caption,script_text,final_video_url,angle,created_at")
        .like("angle", "Modern Standard Arabic spoken educational Reel; footage_source=%; version=5")
    )
    requested_category = os.getenv("PUBLISH_CATEGORY", "").strip()
    if requested_category:
        query = query.eq("category", requested_category)
    result = query.order("created_at", desc=True).limit(100).execute()
    return result.data or []


def get_publication(supabase, job_id: str) -> dict | None:
    result = (
        supabase.table("platform_publications")
        .select("*")
        .eq("job_id", job_id)
        .eq("platform", "youtube")
        .limit(1)
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def ensure_publication(supabase, item: dict) -> dict:
    job_id = item.get("job_id")
    if not job_id:
        raise RuntimeError("Content record has no job_id.")
    existing = get_publication(supabase, job_id)
    if existing:
        return existing
    try:
        supabase.table("platform_publications").insert({
            "job_id": job_id,
            "platform": "youtube",
            "status": PENDING,
            "attempts": 0,
        }).execute()
    except Exception:
        existing = get_publication(supabase, job_id)
        if existing:
            return existing
        raise
    created = get_publication(supabase, job_id)
    if not created:
        raise RuntimeError("YouTube publication record was not found after insertion.")
    return created


def claim_publication(supabase, publication: dict) -> dict | None:
    publication_id = publication.get("id")
    if not publication_id:
        raise RuntimeError("YouTube publication record has no ID.")
    attempts = int(publication.get("attempts") or 0)
    result = (
        supabase.table("platform_publications")
        .update({
            "status": PUBLISHING,
            "attempts": attempts + 1,
            "error_message": None,
            "updated_at": utc_now_iso(),
        })
        .eq("id", publication_id)
        .eq("status", PENDING)
        .select("*")
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def select_and_claim(supabase) -> tuple[dict, dict] | None:
    for item in fetch_pending_content(supabase):
        job_id = item.get("job_id")
        if not job_id:
            continue
        publication = ensure_publication(supabase, item)
        if publication.get("status") != PENDING:
            continue
        claimed = claim_publication(supabase, publication)
        if claimed:
            return item, claimed
    return None


def build_metadata(item: dict) -> dict:
    title = (item.get("yt_title") or item.get("topic") or "معلومة تقنية مفيدة").strip()
    title = title[:100]
    description = (
        item.get("yt_description")
        or item.get("ig_caption")
        or item.get("script_text")
        or ""
    ).strip()
    if "#Shorts" not in description and "#shorts" not in description.lower():
        description = (description + "\n\n#Shorts").strip()
    return {
        "snippet": {
            "title": title,
            "description": description[:5000],
            "categoryId": "28",
            "defaultLanguage": "ar",
        },
        "status": {
            "privacyStatus": os.getenv("YOUTUBE_PRIVACY_STATUS", "public").strip().lower(),
            "selfDeclaredMadeForKids": False,
        },
    }


def download_video(url: str, target: Path) -> None:
    if not url.startswith("https://"):
        raise ValueError("Video URL must use HTTPS.")
    total = 0
    max_bytes = 1024 * 1024 * 1024
    with requests.get(url, stream=True, timeout=(30, 180)) as response:
        response.raise_for_status()
        with target.open("wb") as output:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise RuntimeError("Video exceeds the 1 GiB upload safety limit.")
                output.write(chunk)
    if total < 100_000:
        raise RuntimeError("Downloaded video is unexpectedly small.")


def create_upload_session(access_token: str, metadata: dict, size: int) -> str:
    response = requests.post(
        UPLOAD_URL,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Authorization": "Bearer " + access_token,
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(size),
        },
        json=metadata,
        timeout=45,
    )
    if not response.ok:
        raise RuntimeError(f"YouTube upload session creation failed: HTTP {response.status_code}")
    location = response.headers.get("Location")
    if not location or not location.startswith("https://"):
        raise RuntimeError("YouTube did not return a valid resumable upload URL.")
    return location


def upload_video(access_token: str, video_path: Path, metadata: dict) -> str:
    size = video_path.stat().st_size
    upload_url = create_upload_session(access_token, metadata, size)
    with video_path.open("rb") as video:
        response = requests.put(
            upload_url,
            data=video,
            headers={"Content-Type": "video/mp4", "Content-Length": str(size)},
            timeout=(60, 900),
        )
    if response.status_code not in (200, 201):
        raise RuntimeError(f"YouTube media upload failed: HTTP {response.status_code}")
    video_id = response.json().get("id")
    if not video_id:
        raise RuntimeError("YouTube upload response did not contain a video ID.")
    return str(video_id)


def record_success(supabase, publication_id: str, video_id: str) -> str:
    url = "https://www.youtube.com/shorts/" + video_id
    result = (
        supabase.table("platform_publications")
        .update({
            "status": PUBLISHED,
            "platform_media_id": video_id,
            "platform_post_url": url,
            "published_at": utc_now_iso(),
            "error_message": None,
            "updated_at": utc_now_iso(),
        })
        .eq("id", publication_id)
        .eq("status", PUBLISHING)
        .select("*")
        .execute()
    )
    if not result.data:
        raise RuntimeError("YouTube upload succeeded but its publication record could not be confirmed.")
    return url


def record_failure(supabase, publication_id: str, exc: Exception) -> None:
    supabase.table("platform_publications").update({
        "status": FAILED,
        "error_message": f"{type(exc).__name__}: YouTube publishing operation failed."[:1000],
        "updated_at": utc_now_iso(),
    }).eq("id", publication_id).eq("status", PUBLISHING).execute()


def main() -> None:
    required = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
    missing = [name for name in required if not os.getenv(name, "").strip()]
    if missing:
        log.info("YOUTUBE_NOT_CONFIGURED: missing OAuth secrets; skipping YouTube without affecting Instagram.")
        output = os.getenv("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as handle:
                handle.write("youtube_status=not_configured\n")
        return

    supabase = get_supabase()
    selected = select_and_claim(supabase)
    if selected is None:
        log.info("No pending YouTube publications.")
        output = os.getenv("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as handle:
                handle.write("youtube_status=no_content\n")
        return

    item, publication = selected
    publication_id = publication["id"]
    upload_started = False
    try:
        video_url = (item.get("final_video_url") or "").strip()
        if not video_url.startswith("https://"):
            raise ValueError("Content record does not contain a valid HTTPS video URL.")
        metadata = build_metadata(item)
        access_token = refresh_access_token()
        with tempfile.TemporaryDirectory(prefix="youtube-short-") as folder:
            video_path = Path(folder) / "short.mp4"
            download_video(video_url, video_path)
            session_url = create_upload_session(access_token, metadata, video_path.stat().st_size)
            upload_started = True
            with video_path.open("rb") as video:
                size = video_path.stat().st_size
                response = requests.put(
                    session_url,
                    data=video,
                    headers={"Content-Type": "video/mp4", "Content-Length": str(size)},
                    timeout=(60, 900),
                )
            if response.status_code not in (200, 201):
                raise RuntimeError(f"YouTube media upload failed: HTTP {response.status_code}")
            video_id = response.json().get("id")
            if not video_id:
                raise RuntimeError("YouTube upload response did not contain a video ID.")
        post_url = record_success(supabase, publication_id, str(video_id))
        log.info("YOUTUBE_PUBLISHED job_id=%s url=%s", item["job_id"], post_url)
        output = os.getenv("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as handle:
                handle.write("youtube_status=success\n")
                handle.write("youtube_post_url=" + post_url + "\n")
    except Exception as exc:
        if upload_started:
            log.critical("YouTube upload outcome may be uncertain; keeping PUBLISHING to prevent duplicates.")
        else:
            try:
                record_failure(supabase, publication_id, exc)
            except Exception:
                log.exception("Could not record YouTube publication failure.")
        raise


if __name__ == "__main__":
    main()
