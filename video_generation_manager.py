"""Free-promotion-gated AI video generation through Agnes Video 2.5 Flash.

The provider is deliberately disabled unless the repository variable
AGNES_FREE_PROMO_CONFIRMED is explicitly set to "true". This prevents an
expired promotion from silently switching the project to list-price billing.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

logger = logging.getLogger("video_generation_manager")

API_ROOT = "https://apihub.agnes-ai.com"
MODEL = "agnes-video-2.5-flash"
DEFAULT_MIN_INTERVAL = 60
POLL_INTERVAL = 2
MAX_POLL_SECONDS = 900
MIN_VIDEO_BYTES = 50_000


class VideoProviderError(RuntimeError):
    """A safe, provider-neutral video-generation error."""


def _required_agnes_key() -> str:
    key = os.getenv("AGNES_API_KEY", "").strip()
    if not key:
        raise VideoProviderError("AGNES_API_KEY is not configured.")
    if os.getenv("AGNES_FREE_PROMO_CONFIRMED", "").strip().lower() != "true":
        raise VideoProviderError(
            "Agnes Video 2.5 Flash is disabled until its current $0 promotion "
            "is explicitly confirmed in the repository variable "
            "AGNES_FREE_PROMO_CONFIRMED=true."
        )
    return key


def validate_video_provider_config(engine: str) -> None:
    engine = (engine or "").strip().lower()
    if engine == "agnes":
        _required_agnes_key()
        return
    if engine == "pixabay":
        return
    raise VideoProviderError(f"Unsupported VIDEO_ENGINE={engine!r}.")


def _request_json(method: str, url: str, key: str, **kwargs) -> dict:
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.update({
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    })
    # GET requests are safe to retry on transient failures. POST is not generally
    # retried because an ambiguous response could create duplicate paid jobs. The
    # provider's explicit "video queue is full" 503 is a rejection before enqueue,
    # so that one condition gets a small, bounded retry window.
    attempts = 4
    response = None
    for attempt in range(attempts):
        try:
            response = requests.request(
                method, url, headers=headers, timeout=60, **kwargs
            )
        except requests.RequestException as exc:
            if method.upper() == "GET" and attempt + 1 < attempts:
                time.sleep(min(8, 2 ** attempt))
                continue
            raise VideoProviderError(
                f"Agnes video API network failure ({type(exc).__name__}); "
                "the request outcome may be unknown, so it was not resubmitted."
            ) from exc

        retryable_get = (
            method.upper() == "GET"
            and response.status_code in {408, 429, 500, 502, 503, 504}
        )
        queue_full_rejection = False
        if method.upper() == "POST" and response.status_code == 503:
            try:
                error_payload = response.json()
                error_detail = str(
                    error_payload.get("detail")
                    or (error_payload.get("error") or {}).get("message")
                    or error_payload.get("message")
                    or ""
                ).lower()
            except (ValueError, AttributeError):
                error_detail = str(getattr(response, "text", "")).lower()
            queue_full_rejection = any(
                phrase in error_detail
                for phrase in ("queue is full", "video queue is full", "queue full")
            )

        should_retry = retryable_get or queue_full_rejection
        if not should_retry or attempt + 1 >= attempts:
            break

        retry_after = getattr(response, "headers", {}).get("Retry-After", "")
        if retry_after.isdigit():
            delay = min(120, max(1, int(retry_after)))
        elif queue_full_rejection:
            delay = min(120, 30 * (2 ** attempt))
        else:
            delay = min(8, 2 ** attempt)
        logger.warning(
            "Agnes returned a retryable %s response; retrying in %ss "
            "(attempt %s/%s).",
            response.status_code, delay, attempt + 2, attempts,
        )
        time.sleep(delay)
    if response is None:
        raise VideoProviderError("Agnes video API did not return a response.")
    if not response.ok:
        # Never include request headers or credential-bearing data in logs.
        detail = ""
        try:
            payload = response.json()
            detail = str(
                payload.get("detail")
                or (payload.get("error") or {}).get("message")
                or payload.get("message")
                or ""
            )[:500]
        except (ValueError, AttributeError):
            detail = response.text[:300]
        raise VideoProviderError(
            f"Agnes video API returned HTTP {response.status_code}: {detail or 'No detail'}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise VideoProviderError("Agnes video API returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise VideoProviderError("Agnes video API returned an unexpected response.")
    return payload


def generate_agnes_clip(
    prompt: str,
    output_path: Path,
    *,
    seconds: int = 5,
    aspect_ratio: str = "9:16",
    seed: int | None = None,
) -> dict:
    """Generate and download one clip using the explicitly free Flash model."""
    key = _required_agnes_key()
    if not 4 <= int(seconds) <= 12:
        raise ValueError("Agnes Video 2.5 Flash supports 4–12 second clips.")
    if not prompt.strip():
        raise ValueError("Video prompt must not be empty.")
    if aspect_ratio not in {"9:16", "16:9", "1:1", "3:4", "4:3", "21:9"}:
        raise ValueError("Unsupported Agnes aspect ratio.")

    body = {
        "model": MODEL,
        "prompt": prompt.strip(),
        "seconds": str(int(seconds)),
        "mode": "text",
        "size": "720P",
        "aspect_ratio": aspect_ratio,
        "n": 1,
    }
    if seed is not None:
        body["seed"] = int(seed)

    created = _request_json(
        "POST", f"{API_ROOT}/v1/videos", key, json=body
    )
    video_id = created.get("video_id")
    if not video_id:
        raise VideoProviderError("Agnes did not return a video_id.")

    deadline = time.monotonic() + MAX_POLL_SECONDS
    result = None
    while time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        result = _request_json(
            "GET",
            f"{API_ROOT}/agnesapi",
            key,
            params={"video_id": video_id, "model_name": MODEL},
        )
        status = str(result.get("status", "")).lower()
        if status == "completed":
            break
        if status in {"failed", "error", "cancelled"}:
            error = result.get("error") or {}
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise VideoProviderError(
                f"Agnes video generation failed: {message or status}"
            )
    else:
        raise TimeoutError("Agnes video generation exceeded the 15-minute polling limit.")

    video_url = str((result or {}).get("url") or "").strip()
    parsed = urlparse(video_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise VideoProviderError("Agnes completed without a valid HTTPS video URL.")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with requests.get(video_url, stream=True, timeout=(30, 180)) as response:
            response.raise_for_status()
            total = 0
            with output_path.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > 200 * 1024 * 1024:
                        raise VideoProviderError("Generated video exceeded the 200 MB safety limit.")
                    handle.write(chunk)
    except requests.RequestException as exc:
        output_path.unlink(missing_ok=True)
        raise VideoProviderError(
            f"Could not download generated video ({type(exc).__name__})."
        ) from exc

    if not output_path.is_file() or output_path.stat().st_size < MIN_VIDEO_BYTES:
        output_path.unlink(missing_ok=True)
        raise VideoProviderError("Agnes returned an empty or incomplete video file.")

    return {
        "provider": "Agnes AI",
        "model": MODEL,
        "video_id": str(video_id),
        "duration_seconds": int(seconds),
        "aspect_ratio": aspect_ratio,
        "resolution_tier": "720P",
        "file": output_path.name,
        "file_size_bytes": output_path.stat().st_size,
        "billing_guard": "free-promotion-confirmed",
    }


def generate_ai_scene_videos(
    scenes: list[dict],
    topic: str,
    workdir: Path,
) -> tuple[list[Path], list[dict]]:
    """Generate one distinct AI video per scene, respecting the free-tier request pace."""
    if not scenes:
        raise ValueError("At least one scene is required.")
    _required_agnes_key()

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    min_interval = max(
        0, int(os.getenv("AGNES_VIDEO_MIN_INTERVAL_SECONDS", str(DEFAULT_MIN_INTERVAL)))
    )
    clips: list[Path] = []
    manifest: list[dict] = []
    previous_request_at = None

    for index, scene in enumerate(scenes, start=1):
        if previous_request_at is not None:
            wait = min_interval - (time.monotonic() - previous_request_at)
            if wait > 0:
                logger.info("Respecting Agnes video request pacing: waiting %.1fs.", wait)
                time.sleep(wait)

        heading = str(scene.get("heading", "")).strip()
        description = str(scene.get("body", "")).strip()
        prompt = (
            "Create a vertical 9:16 photorealistic commercial video clip for a polished "
            "Arabic social-media Reel. No text, subtitles, logos, watermarks, or UI labels. "
            f"Overall topic: {topic}. Scene {index}: {heading}. "
            f"Visual action: {description}. "
            "Use natural realistic motion, clear subject movement, cinematic camera motion, "
            "premium lighting, coherent physical details, and a visually rich environment. "
            "The shot must be a moving video, not a still image or slideshow."
        )
        path = workdir / f"ai_scene_{index:02d}.mp4"
        started = time.monotonic()
        item = generate_agnes_clip(
            prompt, path, seconds=5, aspect_ratio="9:16",
            seed=20261214 + index,
        )
        previous_request_at = started
        item.update({"scene": index, "heading": heading})
        clips.append(path)
        manifest.append(item)
        logger.info(
            "AI video scene %s/%s generated by %s (%s bytes).",
            index, len(scenes), item["provider"], item["file_size_bytes"],
        )

    return clips, manifest
