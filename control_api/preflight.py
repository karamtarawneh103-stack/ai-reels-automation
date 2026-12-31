from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from .studio_models import (
    CheckSeverity,
    FacebookVariant,
    InstagramVariant,
    MediaType,
    PlatformPreflightResult,
    PreflightCheck,
    PreflightStatus,
    StudioPlatform,
    StudioPostPayload,
    PreflightReport,
    YouTubeVariant,
)


REQUIRED_PUBLISH_PERMISSIONS: dict[StudioPlatform, tuple[str, ...]] = {
    StudioPlatform.YOUTUBE: ("youtube.upload",),
    StudioPlatform.FACEBOOK: ("pages_manage_posts",),
    StudioPlatform.INSTAGRAM: ("instagram_content_publish",),
}

PLATFORM_LIMITS: dict[str, dict[str, Any]] = {
    "youtube": {
        "title_max_chars": 100,
        "description_max_chars": 5000,
        "tags_max_total_chars": 500,
        "video_required": True,
        "privacy_status_options": ["private", "unlisted", "public"],
    },
    "facebook": {
        "post_types": ["text", "photo", "video", "reel"],
        "message_or_media_required": True,
    },
    "instagram": {
        "caption_max_chars": 2200,
        "hashtags_max": 30,
        "media_required": True,
        "public_media_url_required": True,
        "post_types": ["feed", "reel", "carousel"],
    },
}


def _scope_name(scope: str) -> str:
    value = str(scope or "").strip()
    if "googleapis.com/auth/" in value:
        return value.rsplit("/", 1)[-1]
    return value


def _connection_token_expired(connection: dict[str, Any], now: datetime) -> bool:
    raw = connection.get("token_expires_at")
    if not raw:
        return False
    try:
        expires_at = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if expires_at.tzinfo is None or expires_at.utcoffset() is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        return expires_at <= now
    except (TypeError, ValueError, OverflowError):
        # Fail closed when an expiry value exists but cannot be interpreted safely.
        return True


def _connections_for_platform(
    platform: StudioPlatform,
    connections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [row for row in connections if row.get("platform") == platform.value]


def _connection_for_platform(
    platform: StudioPlatform,
    connections: list[dict[str, Any]],
    *,
    expected_account_id: str | None = None,
) -> dict[str, Any] | None:
    rows = _connections_for_platform(platform, connections)
    target_id = str(expected_account_id or "").strip()
    if target_id:
        rows = [row for row in rows if str(row.get("external_account_id") or "").strip() == target_id]
    connected = next((row for row in rows if row.get("connection_status") == "connected"), None)
    return connected or (rows[0] if rows else None)


def _add_check(
    checks: list[PreflightCheck],
    code: str,
    severity: CheckSeverity,
    field: str,
    message: str,
) -> None:
    checks.append(
        PreflightCheck(
            code=code,
            severity=severity,
            field=field,
            message=message,
        )
    )


def _media_checks(payload: StudioPostPayload, checks: list[PreflightCheck]) -> None:
    media = payload.media
    if media.media_type == MediaType.NONE:
        if media.mime_type or media.size_mb is not None or media.duration_sec is not None:
            _add_check(
                checks,
                "media_metadata_without_media",
                CheckSeverity.WARNING,
                "media",
                "Media metadata was supplied while media_type is none.",
            )
        return

    if media.size_mb is None:
        _add_check(
            checks,
            "media_size_not_declared",
            CheckSeverity.WARNING,
            "media.size_mb",
            "Media size has not been declared; the source file has not been inspected.",
        )
    if media.mime_type:
        is_video = media.mime_type.lower().startswith("video/")
        is_image = media.mime_type.lower().startswith("image/")
        if media.media_type == MediaType.VIDEO and not is_video:
            _add_check(
                checks,
                "media_mime_type_mismatch",
                CheckSeverity.ERROR,
                "media.mime_type",
                "A video media type requires a video MIME type.",
            )
        if media.media_type == MediaType.IMAGE and not is_image:
            _add_check(
                checks,
                "media_mime_type_mismatch",
                CheckSeverity.ERROR,
                "media.mime_type",
                "An image media type requires an image MIME type.",
            )


def _validate_youtube(
    payload: StudioPostPayload,
    variant: YouTubeVariant,
    checks: list[PreflightCheck],
) -> dict[str, Any]:
    title = variant.title or ""
    description = variant.description or payload.master_text
    tags = variant.tags

    if not title:
        _add_check(checks, "youtube_title_required", CheckSeverity.ERROR, "variants.youtube.title", "A YouTube video title is required.")
    elif len(title) > 100:
        _add_check(checks, "youtube_title_too_long", CheckSeverity.ERROR, "variants.youtube.title", "YouTube titles may contain at most 100 characters.")
    if "<" in title or ">" in title:
        _add_check(checks, "youtube_title_angle_brackets", CheckSeverity.ERROR, "variants.youtube.title", "YouTube titles cannot contain angle brackets.")

    if "<" in description or ">" in description:
        _add_check(checks, "youtube_description_angle_brackets", CheckSeverity.ERROR, "variants.youtube.description", "YouTube descriptions cannot contain angle brackets.")
    if len(description) > 5000:
        _add_check(checks, "youtube_description_too_long", CheckSeverity.ERROR, "variants.youtube.description", "YouTube descriptions may contain at most 5,000 characters.")

    tag_length = sum(len(tag) + (2 if " " in tag else 0) for tag in tags) + max(0, len(tags) - 1)
    if tag_length > 500:
        _add_check(checks, "youtube_tags_too_long", CheckSeverity.ERROR, "variants.youtube.tags", "The combined YouTube tag length may not exceed 500 characters.")

    if payload.media.media_type != MediaType.VIDEO:
        _add_check(checks, "youtube_video_required", CheckSeverity.ERROR, "media.media_type", "A video asset is required for a YouTube upload.")

    if variant.is_short and payload.media.aspect_ratio and payload.media.aspect_ratio > 1:
        _add_check(checks, "youtube_short_not_portrait", CheckSeverity.WARNING, "media.aspect_ratio", "The selected Short media is not portrait-oriented; verify the intended presentation.")
    if variant.is_short and payload.media.duration_sec is not None:
        if payload.media.duration_sec > 180:
            _add_check(checks, "youtube_short_duration_over_180s", CheckSeverity.ERROR, "media.duration_sec", "YouTube Shorts must not exceed 180 seconds.")
        elif payload.media.duration_sec > 60:
            _add_check(checks, "youtube_short_duration_over_60s", CheckSeverity.WARNING, "media.duration_sec", "This Short is longer than 60 seconds; verify current platform eligibility and presentation.")

    return {
        "title": title,
        "description": description,
        "tags": tags,
        "privacy_status": variant.privacy_status,
        "is_short": variant.is_short,
        "has_thumbnail": variant.has_thumbnail,
    }


def _validate_facebook(
    payload: StudioPostPayload,
    variant: FacebookVariant,
    checks: list[PreflightCheck],
) -> dict[str, Any]:
    message = variant.message or payload.master_text
    media_type = payload.media.media_type
    if variant.post_type == "text":
        if not message and media_type == MediaType.NONE:
            _add_check(checks, "facebook_content_required", CheckSeverity.ERROR, "variants.facebook.message", "A Facebook Page post needs text or media.")
        if media_type != MediaType.NONE:
            _add_check(checks, "facebook_post_type_media_mismatch", CheckSeverity.ERROR, "media.media_type", "A text post cannot include a media type; select photo, video, or reel.")
    elif variant.post_type == "photo" and media_type != MediaType.IMAGE:
        _add_check(checks, "facebook_photo_required", CheckSeverity.ERROR, "media.media_type", "A photo post requires image media.")
    elif variant.post_type in {"video", "reel"} and media_type != MediaType.VIDEO:
        _add_check(checks, "facebook_video_required", CheckSeverity.ERROR, "media.media_type", "A video or Reel post requires video media.")

    if variant.link_url and not variant.link_url.startswith("https://"):
        _add_check(checks, "facebook_link_must_be_https", CheckSeverity.ERROR, "variants.facebook.link_url", "Facebook link URLs must use HTTPS.")

    return {
        "message": message,
        "post_type": variant.post_type,
        "link_url": variant.link_url,
        "first_comment": variant.first_comment,
    }


def _combined_instagram_hashtags(caption: str, explicit: list[str]) -> list[str]:
    caption_tags = re.findall(r"(?<![\w])#([\w]+)", caption, flags=re.UNICODE)
    combined: list[str] = []
    seen: set[str] = set()
    for raw_tag in [*caption_tags, *explicit]:
        tag = str(raw_tag).strip().lstrip("#")
        key = tag.casefold()
        if tag and key not in seen:
            seen.add(key)
            combined.append(tag)
    return combined


def _validate_instagram(
    payload: StudioPostPayload,
    variant: InstagramVariant,
    checks: list[PreflightCheck],
) -> dict[str, Any]:
    caption = variant.caption or payload.master_text
    media_type = payload.media.media_type
    hashtags = _combined_instagram_hashtags(caption, variant.hashtags)

    if not caption and media_type == MediaType.NONE:
        _add_check(checks, "instagram_content_required", CheckSeverity.ERROR, "variants.instagram.caption", "Instagram requires a caption or media.")
    if media_type == MediaType.NONE:
        _add_check(checks, "instagram_media_required", CheckSeverity.ERROR, "media.media_type", "Instagram feed, Reel, and carousel publishing require media.")
    if not payload.media.has_public_url and payload.media.asset_id is None:
        _add_check(checks, "instagram_public_media_url_required", CheckSeverity.ERROR, "media.asset_id", "ارفع الصورة أو الفيديو إلى مكتبة HT STUDIO قبل النشر.")
    if len(caption) > 2200:
        _add_check(checks, "instagram_caption_too_long", CheckSeverity.ERROR, "variants.instagram.caption", "Instagram captions may contain at most 2,200 characters.")
    if len(hashtags) > 30:
        _add_check(checks, "instagram_hashtags_over_30", CheckSeverity.ERROR, "variants.instagram.hashtags", "Use no more than 30 unique hashtags across the Instagram caption and hashtag list.")

    expected_media = {
        "feed": {MediaType.IMAGE, MediaType.VIDEO},
        "reel": {MediaType.VIDEO},
        "carousel": {MediaType.CAROUSEL},
    }[variant.post_type]
    if media_type != MediaType.NONE and media_type not in expected_media:
        _add_check(checks, "instagram_post_type_media_mismatch", CheckSeverity.ERROR, "media.media_type", "The selected Instagram post type does not match the media type.")

    if variant.post_type == "carousel":
        count = payload.media.item_count
        if count is None:
            _add_check(checks, "instagram_carousel_item_count_required", CheckSeverity.ERROR, "media.item_count", "Declare the number of carousel items before preflight can validate this post.")
        elif not 2 <= count <= 10:
            _add_check(checks, "instagram_carousel_item_count_invalid", CheckSeverity.ERROR, "media.item_count", "Instagram carousels must contain between 2 and 10 items.")
    elif payload.media.item_count is not None:
        _add_check(checks, "media_item_count_not_applicable", CheckSeverity.WARNING, "media.item_count", "An item count was supplied for a non-carousel Instagram post.")

    return {
        "caption": caption,
        "post_type": variant.post_type,
        "hashtags": hashtags,
        "has_cover": variant.has_cover,
        "carousel_item_count": payload.media.item_count if variant.post_type == "carousel" else None,
    }



def _idempotency_key(payload: StudioPostPayload) -> str:
    canonical_data = payload.model_dump(mode="json")
    canonical_data["target_platforms"] = sorted(canonical_data["target_platforms"])
    if payload.scheduled_for is not None:
        canonical_data["scheduled_for"] = (
            payload.scheduled_for.astimezone(timezone.utc)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )
    canonical = json.dumps(
        canonical_data,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()



def evaluate_studio_preflight(
    payload: StudioPostPayload,
    connections: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> PreflightReport:
    """Validate platform content and real owner-scoped connection scopes; never publish or persist."""
    current_time = now or datetime.now(timezone.utc)
    results: list[PlatformPreflightResult] = []

    for platform in payload.target_platforms:
        checks: list[PreflightCheck] = []
        variant_obj = payload.variants.get(platform.value)
        expected_account_id = None
        if platform == StudioPlatform.FACEBOOK and isinstance(variant_obj, FacebookVariant):
            expected_account_id = variant_obj.facebook_page_id
        elif platform == StudioPlatform.INSTAGRAM and isinstance(variant_obj, InstagramVariant):
            expected_account_id = variant_obj.instagram_account_id
        connection = _connection_for_platform(
            platform, connections, expected_account_id=expected_account_id
        )
        stored_connection_status = str((connection or {}).get("connection_status") or "missing")
        token_expired = bool(connection and _connection_token_expired(connection, current_time))
        connection_status = (
            "reauthorization_required"
            if token_expired and stored_connection_status == "connected"
            else stored_connection_status
        )
        missing_permissions: list[str] = []
        simulation_ready = False
        normalized_preview: dict[str, Any] = {}

        _media_checks(payload, checks)

        variant = payload.variants.get(platform.value)
        if platform == StudioPlatform.YOUTUBE:
            if variant is None:
                _add_check(checks, "youtube_variant_missing", CheckSeverity.ERROR, "variants.youtube", "A YouTube-specific variant is required.")
            elif isinstance(variant, YouTubeVariant):
                normalized_preview = _validate_youtube(payload, variant, checks)
            else:
                _add_check(checks, "youtube_variant_invalid", CheckSeverity.ERROR, "variants.youtube", "The YouTube variant has an invalid shape.")
        elif platform == StudioPlatform.FACEBOOK:
            if variant is None:
                variant = FacebookVariant()
            if isinstance(variant, FacebookVariant):
                normalized_preview = _validate_facebook(payload, variant, checks)
            else:
                _add_check(checks, "facebook_variant_invalid", CheckSeverity.ERROR, "variants.facebook", "The Facebook variant has an invalid shape.")
        elif platform == StudioPlatform.INSTAGRAM:
            if variant is None:
                variant = InstagramVariant()
            if isinstance(variant, InstagramVariant):
                normalized_preview = _validate_instagram(payload, variant, checks)
            else:
                _add_check(checks, "instagram_variant_invalid", CheckSeverity.ERROR, "variants.instagram", "The Instagram variant has an invalid shape.")

        if payload.scheduled_for is not None and payload.scheduled_for <= current_time:
            _add_check(checks, "schedule_must_be_in_future", CheckSeverity.ERROR, "scheduled_for", "The scheduled time must be in the future.")

        if connection is None or stored_connection_status != "connected":
            _add_check(checks, "platform_not_connected", CheckSeverity.ERROR, "connection_status", "A connected account is required for this platform.")
            status_value = PreflightStatus.BLOCKED_DISCONNECTED
        else:
            granted = {
                _scope_name(scope)
                for scope in (connection.get("granted_scopes") or [])
                if isinstance(scope, str)
            }
            required = REQUIRED_PUBLISH_PERMISSIONS[platform]
            missing_permissions = [scope for scope in required if _scope_name(scope) not in granted]
            if missing_permissions:
                _add_check(
                    checks,
                    "publish_permission_missing",
                    CheckSeverity.ERROR,
                    "granted_scopes",
                    "The connected account does not currently grant all permissions required for publishing.",
                )

            # Missing publishing scopes are authorization blockers, not content-validation failures.
            has_validation_errors = any(
                check.severity == CheckSeverity.ERROR and check.code != "publish_permission_missing"
                for check in checks
            )
            simulation_ready = not has_validation_errors and not token_expired
            if has_validation_errors:
                status_value = PreflightStatus.BLOCKED_VALIDATION_ERROR
            elif token_expired:
                _add_check(checks, "connection_token_expired", CheckSeverity.ERROR, "token_expires_at", "The connected account token has expired; reauthorization is required before this workflow can proceed.")
                status_value = PreflightStatus.BLOCKED_REAUTHORIZATION_REQUIRED
            elif missing_permissions:
                status_value = PreflightStatus.BLOCKED_NEEDS_PERMISSION
            else:
                status_value = PreflightStatus.READY_FOR_DRY_RUN

        if status_value == PreflightStatus.BLOCKED_DISCONNECTED:
            missing_permissions = list(REQUIRED_PUBLISH_PERMISSIONS[platform])

        results.append(
            PlatformPreflightResult(
                platform=platform,
                status=status_value,
                connection_status=connection_status,
                simulation_ready=simulation_ready,
                missing_permissions=missing_permissions,
                checks=checks,
                normalized_preview=normalized_preview,
            )
        )

    overall_status = (
        "ready_for_dry_run"
        if results and all(result.status == PreflightStatus.READY_FOR_DRY_RUN for result in results)
        else "blocked"
    )
    return PreflightReport(
        overall_status=overall_status,
        simulation_status=("ready" if results and all(result.simulation_ready for result in results) else "blocked"),
        idempotency_key=_idempotency_key(payload),
        results=results,
    )


def build_platform_capabilities(connections: list[dict[str, Any]]) -> dict[str, Any]:
    """Return public platform limits and the authenticated owner's safe connection readiness."""
    platforms: dict[str, Any] = {}
    for platform in StudioPlatform:
        connection = _connection_for_platform(platform, connections)
        stored_connection_status = str((connection or {}).get("connection_status") or "missing")
        token_expired = bool(connection and _connection_token_expired(connection, datetime.now(timezone.utc)))
        connection_status = (
            "reauthorization_required"
            if token_expired and stored_connection_status == "connected"
            else stored_connection_status
        )
        if connection is None or stored_connection_status != "connected":
            missing = list(REQUIRED_PUBLISH_PERMISSIONS[platform])
        else:
            granted = {
                _scope_name(scope)
                for scope in (connection.get("granted_scopes") or [])
                if isinstance(scope, str)
            }
            missing = [
                scope for scope in REQUIRED_PUBLISH_PERMISSIONS[platform]
                if _scope_name(scope) not in granted
            ]
        connected_accounts = [
            {
                "external_account_id": str(row.get("external_account_id") or "").strip(),
                "account_name": str(row.get("account_name") or row.get("external_account_id") or "").strip(),
            }
            for row in _connections_for_platform(platform, connections)
            if row.get("connection_status") == "connected"
            and str(row.get("external_account_id") or "").strip()
            and not _connection_token_expired(row, datetime.now(timezone.utc))
        ]
        platforms[platform.value] = {
            "limits": PLATFORM_LIMITS[platform.value],
            "connection_status": connection_status,
            "account_name": (connection or {}).get("account_name"),
            "external_account_id": (connection or {}).get("external_account_id"),
            "accounts": connected_accounts,
            "missing_permissions": missing,
            "can_publish": False,
        }
    return {
        "platforms": platforms,
        "persistence_mode": "browser_local_only",
        "publishing_mode": "dry_run_only",
    }
