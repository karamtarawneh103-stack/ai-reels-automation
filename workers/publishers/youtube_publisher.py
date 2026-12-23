"""Official YouTube Data API v3 resumable publisher with strict safety gates.

Supports:
- DRY_RUN mode (zero network requests, deterministic simulation)
- Explicit payload validation (title, description, tags, privacy, publishAt)
- Idempotency check (blocks duplicate uploads when external_id already exists)
- Resumable upload initiation, chunked upload with retry/backoff, and
  processingStatus / uploadStatus polling
- Structured mapping for official YouTube API error reasons
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import httpx

YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
ALLOWED_PRIVACY_STATUSES = frozenset({"private", "unlisted", "public"})
KNOWN_YOUTUBE_ERRORS = frozenset({
    "invalidTitle",
    "invalidPublishAt",
    "uploadLimitExceeded",
    "quotaExceeded",
    "forbidden",
    "insufficientPermissions",
    "processingFailure",
})


class YouTubePublishError(RuntimeError):
    """Safe, structured error for YouTube validation, upload, or processing failures."""

    def __init__(self, error_code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable


def _parse_iso_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _parse_utc_now(now: datetime | None) -> datetime:
    if isinstance(now, datetime):
        return now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def validate_youtube_payload(
    payload: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate YouTube metadata and enforce private+future rules for publishAt."""
    title = str(payload.get("title") or "").strip()
    if not title or len(title) > 100:
        raise YouTubePublishError("invalidTitle", "YouTube title must be between 1 and 100 characters.")

    description = str(payload.get("description") or "").strip()
    if len(description) > 5000:
        raise YouTubePublishError("invalidDescription", "YouTube description cannot exceed 5000 characters.")

    raw_tags = payload.get("tags") or []
    tags = [str(tag).strip() for tag in raw_tags if str(tag).strip()] if isinstance(raw_tags, list) else []
    if sum(len(tag) for tag in tags) > 500:
        raise YouTubePublishError("invalidTags", "Total length of YouTube tags cannot exceed 500 characters.")

    privacy = str(payload.get("privacy_status") or payload.get("privacyStatus") or "private").strip().lower()
    if privacy not in ALLOWED_PRIVACY_STATUSES:
        raise YouTubePublishError("invalidPrivacyStatus", "YouTube privacyStatus must be private, unlisted, or public.")

    publish_at_raw = payload.get("publish_at") or payload.get("publishAt")
    publish_at_iso: str | None = None
    if publish_at_raw:
        if privacy != "private":
            raise YouTubePublishError(
                "invalidPublishAt",
                "YouTube scheduled publishAt requires privacyStatus='private'.",
            )
        parsed = _parse_iso_utc(publish_at_raw)
        current = _parse_utc_now(now)
        if parsed is None or parsed <= current:
            raise YouTubePublishError(
                "invalidPublishAt",
                "YouTube publishAt must be a valid future UTC ISO-8601 timestamp.",
            )
        publish_at_iso = parsed.strftime("%Y-%m-%dT%H:%M:%SZ")

    snippet: dict[str, Any] = {
        "title": title,
        "description": description,
        "categoryId": str(payload.get("category_id") or "22"),
    }
    if tags:
        snippet["tags"] = tags

    status: dict[str, Any] = {"privacyStatus": privacy}
    if publish_at_iso:
        status["publishAt"] = publish_at_iso

    return {"snippet": snippet, "status": status}


def _extract_youtube_error(response: httpx.Response) -> YouTubePublishError:
    status = response.status_code
    reason = ""
    try:
        body = response.json()
        errors = ((body.get("error") or {}).get("errors") or []) if isinstance(body, dict) else []
        if errors and isinstance(errors[0], dict):
            reason = str(errors[0].get("reason") or "")
    except ValueError:
        reason = ""

    if reason in KNOWN_YOUTUBE_ERRORS:
        retryable = reason in {"quotaExceeded"} and status == 429
        return YouTubePublishError(reason, f"YouTube API error: {reason}.", retryable=retryable)
    if status == 401:
        return YouTubePublishError("reauthorization_required", "YouTube access token expired or revoked.")
    if status == 403:
        return YouTubePublishError("insufficientPermissions", "YouTube permissions are insufficient for upload.")
    if status >= 500 or status == 429:
        return YouTubePublishError("network_error", "Transient YouTube API error.", retryable=True)
    return YouTubePublishError("upload_failed", f"YouTube upload rejected with HTTP {status}.")


class YouTubePublisher:
    """Resumable YouTube uploader with fail-closed DRY_RUN and idempotency checks."""

    def __init__(
        self,
        access_token_provider: Callable[[], str],
        *,
        execution_mode: str = "dry_run",
        chunk_size: int = 256 * 1024 * 4,
        max_retries: int = 3,
    ) -> None:
        if execution_mode not in {"dry_run", "live"}:
            raise YouTubePublishError("invalid_mode", "execution_mode must be 'dry_run' or 'live'.")
        self._token_provider = access_token_provider
        self._execution_mode = execution_mode
        self._chunk_size = max(256 * 1024, chunk_size)
        self._max_retries = max(1, max_retries)

    async def publish_video(
        self,
        *,
        payload: Mapping[str, Any],
        video_bytes: bytes | None = None,
        mime_type: str = "video/mp4",
        existing_external_id: str | None = None,
        user_confirmed: bool = False,
        client: httpx.AsyncClient | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Validate and either simulate (DRY_RUN) or upload a YouTube video (LIVE)."""
        if existing_external_id:
            return {
                "status": "already_published",
                "platform": "youtube",
                "external_id": str(existing_external_id),
                "url": f"https://www.youtube.com/watch?v={existing_external_id}",
                "idempotent_skip": True,
            }

        body = validate_youtube_payload(payload, now=now)

        if self._execution_mode == "dry_run":
            return {
                "status": "dry_run_completed",
                "platform": "youtube",
                "execution_mode": "dry_run",
                "validated_metadata": body,
                "network_called": False,
            }

        if user_confirmed is not True:
            raise YouTubePublishError(
                "confirmation_required",
                "Explicit owner confirmation is required before live YouTube publishing.",
            )
        if not video_bytes:
            raise YouTubePublishError("missing_media", "Video bytes are required for YouTube upload.")

        token = str(self._token_provider() or "").strip()
        if not token:
            raise YouTubePublishError("reauthorization_required", "YouTube access token is unavailable.")

        headers = {"Authorization": f"Bearer {token}"}

        async def run_live(http: httpx.AsyncClient) -> dict[str, Any]:
            init_resp = await http.post(
                YOUTUBE_UPLOAD_URL,
                params={"part": "snippet,status", "uploadType": "resumable"},
                headers={
                    **headers,
                    "X-Upload-Content-Type": mime_type,
                    "X-Upload-Content-Length": str(len(video_bytes)),
                },
                json=body,
            )
            if init_resp.status_code >= 400:
                raise _extract_youtube_error(init_resp)
            upload_url = init_resp.headers.get("Location") or init_resp.headers.get("location")
            if not upload_url:
                raise YouTubePublishError("missing_upload_session", "YouTube did not return a resumable upload URL.")

            total = len(video_bytes)
            offset = 0
            video_id = ""
            while offset < total:
                end = min(offset + self._chunk_size, total)
                chunk = video_bytes[offset:end]
                content_range = f"bytes {offset}-{end - 1}/{total}"
                uploaded_resp: httpx.Response | None = None
                for attempt in range(self._max_retries):
                    try:
                        uploaded_resp = await http.put(
                            upload_url,
                            headers={
                                "Content-Length": str(len(chunk)),
                                "Content-Range": content_range,
                                "Content-Type": mime_type,
                            },
                            content=chunk,
                        )
                    except httpx.HTTPError as exc:
                        if attempt + 1 >= self._max_retries:
                            raise YouTubePublishError("network_error", "YouTube chunk upload failed.", retryable=True) from exc
                        await asyncio.sleep(0.2 * (2 ** attempt))
                        continue
                    if uploaded_resp.status_code in (200, 201, 308):
                        break
                    if uploaded_resp.status_code >= 500 or uploaded_resp.status_code == 429:
                        if attempt + 1 < self._max_retries:
                            await asyncio.sleep(0.2 * (2 ** attempt))
                            continue
                    raise _extract_youtube_error(uploaded_resp)

                if uploaded_resp is None:
                    raise YouTubePublishError("network_error", "YouTube upload did not receive a response.", retryable=True)
                if uploaded_resp.status_code in (200, 201):
                    data = uploaded_resp.json()
                    video_id = str(data.get("id") or "")
                    break
                offset = end

            if not video_id:
                raise YouTubePublishError("missing_video_id", "YouTube upload finished without returning a video ID.")

            return {
                "status": "uploaded",
                "platform": "youtube",
                "external_id": video_id,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "privacy_status": body["status"]["privacyStatus"],
                "publish_at": body["status"].get("publishAt"),
            }

        if client is not None:
            return await run_live(client)
        async with httpx.AsyncClient(timeout=120.0) as http:
            return await run_live(http)

    async def check_processing_status(
        self,
        video_id: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Inspect uploadStatus and processingStatus for an uploaded YouTube video."""
        token = str(self._token_provider() or "").strip()
        if not token:
            raise YouTubePublishError("reauthorization_required", "YouTube access token is unavailable.")

        async def fetch(http: httpx.AsyncClient) -> dict[str, Any]:
            resp = await http.get(
                YOUTUBE_VIDEOS_URL,
                params={"part": "status,processingDetails", "id": video_id},
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code >= 400:
                raise _extract_youtube_error(resp)
            items = (resp.json() or {}).get("items") or []
            if not items:
                raise YouTubePublishError("video_not_found", "Uploaded YouTube video was not found.")
            item = items[0]
            status_obj = item.get("status") or {}
            proc_obj = item.get("processingDetails") or {}
            proc_status = str(proc_obj.get("processingStatus") or "unknown")
            if proc_status == "failed":
                raise YouTubePublishError("processingFailure", "YouTube failed to process the uploaded video.")
            return {
                "video_id": video_id,
                "upload_status": str(status_obj.get("uploadStatus") or "unknown"),
                "processing_status": proc_status,
                "privacy_status": str(status_obj.get("privacyStatus") or "unknown"),
                "publish_at": status_obj.get("publishAt"),
            }

        if client is not None:
            return await fetch(client)
        async with httpx.AsyncClient(timeout=20.0) as http:
            return await fetch(http)
