"""Owner-only live Publish Now orchestration for YouTube, Facebook, and Instagram.

Strictly fails closed:
- Requires authenticated owner listed in HT_STUDIO_ALLOWED_USER_IDS
- Requires explicit confirm_live=True
- Never logs or echoes tokens or raw provider secrets
- Defaults YouTube privacy to 'private' unless explicitly overridden
- Supports Publish Now directly without forcing schedule slots
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import json
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from .meta_graph import configured_graph_version
from .provider_verification import (
    verify_facebook_page_identity,
    verify_instagram_account_identity,
)
from .token_vault import TokenVault
from .youtube_auth import YouTubeTokenRefreshError, ensure_fresh_youtube_access_token
from workers.publishers.youtube_publisher import YouTubePublishError, YouTubePublisher

logger = logging.getLogger(__name__)

ALLOWED_PLATFORMS = frozenset({"youtube", "facebook", "instagram"})
ALLOWED_YOUTUBE_PRIVACY = frozenset({"private", "unlisted", "public"})
ALLOWED_FB_TYPES = frozenset({"text", "photo", "video", "reel"})
ALLOWED_IG_TYPES = frozenset({"image", "reel", "video"})
DEFAULT_MEDIA_BUCKET = "studio-media"



def _build_idempotency_key(
    *,
    owner_id: str,
    platforms: Sequence[str],
    title: str,
    caption: str,
    media_asset_id: str | None,
    facebook_post_type: str,
    instagram_post_type: str,
    youtube_privacy_status: str,
    explicit_key: str | None = None,
    extra: str = "",
) -> str:
    parts = [
        owner_id,
        ",".join(sorted(platforms)),
        (title or "").strip(),
        (caption or "").strip(),
        str(media_asset_id or ""),
        (facebook_post_type or "").strip().lower(),
        (instagram_post_type or "").strip().lower(),
        (youtube_privacy_status or "").strip().lower(),
    ]
    if extra:
        parts.append(extra)
    raw = (
        f"{owner_id}|explicit:{explicit_key.strip()}"
        if explicit_key and explicit_key.strip()
        else "|".join(parts)
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _safe_https_url(value: str) -> bool:
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.netloc) and not parsed.username and not parsed.password


def _claim_durable_publish(
    supabase: Any, owner_id: str, idempotency_key: str, request_fingerprint: str
) -> dict[str, Any] | None:
    """Atomically reserve a permanent owner/key pair; return a completed prior result."""
    table = supabase.table("studio_publish_idempotency")
    row = {
        "owner_user_id": owner_id,
        "idempotency_key": idempotency_key,
        "request_fingerprint": request_fingerprint,
        "status": "in_progress",
        "response_json": None,
    }
    try:
        inserted = table.insert(row).select("idempotency_key").execute()
        if len(getattr(inserted, "data", None) or []) == 1:
            return None
    except Exception:
        pass

    try:
        existing_result = (
            supabase.table("studio_publish_idempotency")
            .select("request_fingerprint,status,response_json")
            .eq("owner_user_id", owner_id)
            .eq("idempotency_key", idempotency_key)
            .limit(1)
            .execute()
        )
        rows = getattr(existing_result, "data", None) or []
    except Exception:
        rows = []
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise LivePublishError(
            "idempotency_store_unavailable",
            "تعذر تثبيت منع التكرار في قاعدة البيانات؛ لم يبدأ النشر.",
            status_code=503,
        )
    existing = rows[0]
    if existing.get("request_fingerprint") != request_fingerprint:
        raise LivePublishError(
            "idempotency_key_conflict",
            "مفتاح منع التكرار مستخدم مسبقاً مع محتوى مختلف.",
            status_code=409,
        )
    if existing.get("status") == "completed" and isinstance(existing.get("response_json"), dict):
        return {**existing["response_json"], "duplicate_prevented": True, "idempotency_key": idempotency_key}
    raise LivePublishError(
        "duplicate_publish_in_flight",
        "هذا الطلب سبق تسجيله أو ما زال قيد المعالجة؛ لن نعيد إرساله تلقائياً لتجنب النشر المكرر.",
        status_code=409,
    )


def _complete_durable_publish(
    supabase: Any, owner_id: str, idempotency_key: str,
    status: str, response: dict[str, Any] | None = None,
) -> None:
    result = (
        supabase.table("studio_publish_idempotency")
        .update({
            "status": status,
            "response_json": response,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        .eq("owner_user_id", owner_id)
        .eq("idempotency_key", idempotency_key)
        .eq("status", "in_progress")
        .select("idempotency_key")
        .execute()
    )
    if len(getattr(result, "data", None) or []) != 1:
        raise LivePublishError(
            "idempotency_persist_failed",
            "تعذر تثبيت نتيجة النشر في سجل منع التكرار؛ لن نعيد محاولة النشر تلقائياً.",
            status_code=503,
        )


class LivePublishError(RuntimeError):
    """Safe, redacted error raised for live publish validation/auth failures."""

    def __init__(self, error_code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.status_code = status_code


def _allowed_owners(allowed_owner_ids: Sequence[str] | None = None) -> set[str]:
    if allowed_owner_ids is not None:
        return {str(item).strip() for item in allowed_owner_ids if str(item).strip()}
    raw = os.getenv("HT_STUDIO_ALLOWED_USER_IDS", "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def verify_owner_authorized(
    owner_user_id: str,
    *,
    allowed_owner_ids: Sequence[str] | None = None,
) -> str:
    """Validate owner UUID and confirm membership in HT_STUDIO_ALLOWED_USER_IDS."""
    try:
        owner = str(UUID(str(owner_user_id)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise LivePublishError("invalid_owner_id", "معرّف المالك غير صالح.", status_code=403) from exc

    allowed = _allowed_owners(allowed_owner_ids)
    if not allowed or owner not in allowed:
        raise LivePublishError(
            "owner_not_allowed",
            "هذا الحساب غير مخوّل بتنفيذ النشر الحي.",
            status_code=403,
        )
    return owner


def _graph_version() -> str:
    """Return the configured Graph API version; fail closed instead of guessing one."""
    version = configured_graph_version()
    if version is None:
        raise LivePublishError(
            "meta_graph_version_missing",
            "إصدار Meta Graph API غير مضبوط على الخادم؛ لم يبدأ النشر.",
            status_code=503,
        )
    return version


def _media_bucket() -> str:
    return (os.getenv("HT_STUDIO_MEDIA_BUCKET") or DEFAULT_MEDIA_BUCKET).strip() or DEFAULT_MEDIA_BUCKET


def _fetch_connected_account(
    supabase: Any,
    owner_id: str,
    platform: str,
    *,
    expected_account_id: str | None = None,
) -> dict[str, Any]:
    query = (
        supabase.table("platform_connections")
        .select(
            "id,external_account_id,account_name,granted_scopes,"
            "access_token_ciphertext,refresh_token_ciphertext,token_expires_at"
        )
        .eq("owner_user_id", owner_id)
        .eq("platform", platform)
        .eq("connection_status", "connected")
    )
    if platform in ("facebook", "instagram"):
        target_id = str(expected_account_id or "").strip()
        if not target_id:
            if platform == "facebook":
                raise LivePublishError(
                    "facebook_page_id_required",
                    "يجب تحديد معرّف صفحة Facebook المستهدفة قبل النشر.",
                    status_code=400,
                )
            raise LivePublishError(
                "instagram_account_id_required",
                "يجب تحديد معرّف حساب Instagram المستهدف قبل النشر.",
                status_code=400,
            )
        query = query.eq("external_account_id", target_id)
        resp = query.limit(2).execute()
        rows = resp.data or []
        if not rows:
            if platform == "facebook":
                raise LivePublishError(
                    "facebook_page_mismatch",
                    "صفحة Facebook المختارة غير مربوطة بحساب المالك أو غير مصرح بها.",
                    status_code=403,
                )
            raise LivePublishError(
                "instagram_account_mismatch",
                "حساب Instagram المختار غير مربوط بحساب المالك أو غير مصرح به.",
                status_code=403,
            )
        if len(rows) > 1:
            code = "facebook_page_ambiguous" if platform == "facebook" else "instagram_account_ambiguous"
            raise LivePublishError(
                code,
                f"يوجد أكثر من اتصال مطابق لحساب {platform} المختار؛ أُوقف النشر احترازياً.",
                status_code=409,
            )
        row = dict(rows[0])
        if str(row.get("external_account_id") or "").strip() != target_id:
            code = "facebook_page_mismatch" if platform == "facebook" else "instagram_account_mismatch"
            raise LivePublishError(
                code,
                f"معرّف حساب {platform} المحفوظ لا يطابق الحساب المختار؛ أُوقف النشر احترازياً.",
                status_code=403,
            )
        return row

    resp = query.limit(1).execute()
    rows = resp.data or []
    if not rows:
        raise LivePublishError(
            "account_not_connected",
            f"لا يوجد حساب {platform} متصل حالياً.",
            status_code=400,
        )
    return dict(rows[0])


def _fetch_media_asset(supabase: Any, owner_id: str, media_asset_id: str) -> dict[str, Any]:
    resp = (
        supabase.table("studio_media_assets")
        .select("id,storage_path,original_filename,media_type,mime_type,size_bytes,status")
        .eq("owner_user_id", owner_id)
        .eq("id", media_asset_id)
        .limit(1)
        .execute()
    )
    rows = resp.data or []
    if not rows:
        raise LivePublishError("media_not_found", "لم يُعثر على ملف الوسائط المحدد.", status_code=404)
    return dict(rows[0])


def _create_signed_media_url(supabase: Any, storage_path: str, expires_in: int = 1800) -> str:
    bucket = _media_bucket()
    storage = supabase.storage.from_(bucket)
    signed = storage.create_signed_url(storage_path, expires_in)
    if isinstance(signed, dict):
        url = signed.get("signedURL") or signed.get("signedUrl") or ""
    else:
        url = getattr(signed, "signed_url", "") or ""
    if not str(url).startswith("https://"):
        raise LivePublishError("media_url_unavailable", "تعذّر إنشاء رابط مؤقت آمن لملف الوسائط.", status_code=502)
    return str(url)


def _download_media_bytes(supabase: Any, storage_path: str) -> bytes:
    bucket = _media_bucket()
    data = supabase.storage.from_(bucket).download(storage_path)
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise LivePublishError("media_download_failed", "تعذّر قراءة بيانات ملف الوسائط.", status_code=502)
    return bytes(data)

def _iter_mp4_boxes(data: bytes, start: int, end: int):
    """Yield bounded ISO-BMFF boxes; malformed/truncated sizes are rejected."""
    offset = start
    while offset < end:
        if end - offset < 8:
            raise ValueError("truncated_box_header")
        size32 = int.from_bytes(data[offset:offset + 4], "big")
        box_type = data[offset + 4:offset + 8]
        header_size = 8
        if size32 == 1:
            if end - offset < 16:
                raise ValueError("truncated_extended_box_header")
            box_size = int.from_bytes(data[offset + 8:offset + 16], "big")
            header_size = 16
        elif size32 == 0:
            box_size = end - offset
        else:
            box_size = size32
        if box_size < header_size or box_size > end - offset:
            raise ValueError("invalid_box_size")
        payload_start = offset + header_size
        box_end = offset + box_size
        yield box_type, payload_start, box_end
        offset = box_end
    if offset != end:
        raise ValueError("box_boundary_mismatch")


def _parse_mp4_mov_metadata(video_bytes: bytes) -> dict[str, float]:
    """Parse movie duration and display dimensions from ISO-BMFF mvhd/tkhd atoms."""
    if not isinstance(video_bytes, (bytes, bytearray)) or len(video_bytes) < 16:
        raise ValueError("video_too_small")
    data = bytes(video_bytes)
    top = list(_iter_mp4_boxes(data, 0, len(data)))
    moov = next((item for item in top if item[0] == b"moov"), None)
    if moov is None:
        raise ValueError("missing_moov")
    movie_children = list(_iter_mp4_boxes(data, moov[1], moov[2]))
    mvhd = next((item for item in movie_children if item[0] == b"mvhd"), None)
    if mvhd is None:
        raise ValueError("missing_mvhd")
    mvhd_payload = data[mvhd[1]:mvhd[2]]
    if len(mvhd_payload) < 20:
        raise ValueError("truncated_mvhd")
    mvhd_version = mvhd_payload[0]
    if mvhd_version == 0:
        timescale = int.from_bytes(mvhd_payload[12:16], "big")
        duration_units = int.from_bytes(mvhd_payload[16:20], "big")
    elif mvhd_version == 1:
        if len(mvhd_payload) < 32:
            raise ValueError("truncated_mvhd_v1")
        timescale = int.from_bytes(mvhd_payload[20:24], "big")
        duration_units = int.from_bytes(mvhd_payload[24:32], "big")
    else:
        raise ValueError("unsupported_mvhd_version")
    if timescale <= 0 or duration_units <= 0 or duration_units == (1 << (32 if mvhd_version == 0 else 64)) - 1:
        raise ValueError("invalid_movie_duration")
    duration = duration_units / timescale

    video_track = None
    for trak in (item for item in movie_children if item[0] == b"trak"):
        trak_children = list(_iter_mp4_boxes(data, trak[1], trak[2]))
        tkhd = next((item for item in trak_children if item[0] == b"tkhd"), None)
        mdia = next((item for item in trak_children if item[0] == b"mdia"), None)
        if tkhd is None or mdia is None:
            continue
        mdia_children = list(_iter_mp4_boxes(data, mdia[1], mdia[2]))
        hdlr = next((item for item in mdia_children if item[0] == b"hdlr"), None)
        if hdlr is None:
            continue
        handler = data[hdlr[1]:hdlr[2]]
        if len(handler) < 12 or handler[8:12] != b"vide":
            continue
        tkhd_payload = data[tkhd[1]:tkhd[2]]
        if not tkhd_payload:
            raise ValueError("empty_tkhd")
        tkhd_version = tkhd_payload[0]
        matrix_offset = 40 if tkhd_version == 0 else 52 if tkhd_version == 1 else -1
        if matrix_offset < 0:
            raise ValueError("unsupported_tkhd_version")
        if len(tkhd_payload) < matrix_offset + 44:
            raise ValueError("truncated_tkhd")
        matrix = [
            int.from_bytes(tkhd_payload[matrix_offset + i * 4:matrix_offset + (i + 1) * 4], "big", signed=True)
            for i in range(9)
        ]
        width_offset = matrix_offset + 36
        width_fixed = int.from_bytes(tkhd_payload[width_offset:width_offset + 4], "big")
        height_fixed = int.from_bytes(tkhd_payload[width_offset + 4:width_offset + 8], "big")
        width, height = width_fixed >> 16, height_fixed >> 16
        if width <= 0 or height <= 0:
            raise ValueError("invalid_track_dimensions")

        # ISO-BMFF tkhd matrices encode 0/90/180/270-degree display rotation.
        a, b, c, d = matrix[0], matrix[1], matrix[3], matrix[4]
        unit = 1 << 16
        def near_zero(value: int) -> bool:
            return abs(value) <= 256

        def near_unit(value: int) -> bool:
            return abs(abs(value) - unit) <= 256
        if near_zero(a) and near_zero(d) and near_unit(b) and near_unit(c):
            width, height = height, width
        elif near_unit(a) and near_unit(d) and near_zero(b) and near_zero(c):
            pass
        else:
            raise ValueError("unsupported_track_rotation")
        video_track = (width, height)
        break
    if video_track is None:
        raise ValueError("missing_video_track")
    return {"width": video_track[0], "height": video_track[1], "duration_sec": duration}


def _probe_instagram_reel_metadata(video_bytes: bytes) -> dict[str, float]:
    """Read actual video dimensions/duration; use stdlib ISO-BMFF parser only without ffprobe."""
    if not isinstance(video_bytes, (bytes, bytearray)) or not video_bytes:
        raise LivePublishError("instagram_media_invalid", "ملف Reel فارغ أو غير صالح.")
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        try:
            return _parse_mp4_mov_metadata(bytes(video_bytes))
        except Exception:
            raise LivePublishError(
                "instagram_media_invalid",
                "تعذّر قراءة أبعاد ومدة الفيديو من ترويسات MP4/MOV؛ ارفع ملف فيديو صالحاً ثم أعد المحاولة.",
            ) from None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4") as media_file:
            media_file.write(bytes(video_bytes))
            media_file.flush()
            completed = subprocess.run(
                [
                    ffprobe, "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=width,height,duration:format=duration",
                    "-of", "json", media_file.name,
                ],
                check=True, capture_output=True, text=True, timeout=15,
            )
        payload = json.loads(completed.stdout or "{}")
        streams = payload.get("streams") or []
        if not streams:
            raise ValueError("missing_video_stream")
        stream = streams[0]
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
        raw_duration = stream.get("duration") or (payload.get("format") or {}).get("duration")
        duration = float(raw_duration)
        if width <= 0 or height <= 0 or duration <= 0:
            raise ValueError("invalid_video_metadata")
        return {"width": width, "height": height, "duration_sec": duration}
    except Exception:
        raise LivePublishError(
            "instagram_media_invalid",
            "تعذّر قراءة أبعاد ومدة الفيديو. يرجى رفع ملف MP4 صالح ثم المحاولة.",
        ) from None

def _validate_instagram_reel_media(video_bytes: bytes) -> None:
    metadata = _probe_instagram_reel_metadata(video_bytes)
    width, height = metadata["width"], metadata["height"]
    duration = metadata["duration_sec"]
    ratio = width / height if height else 0
    if abs(ratio - (9 / 16)) > 0.01:
        raise LivePublishError(
            "instagram_reel_aspect_ratio_invalid",
            "أبعاد Reel غير مناسبة؛ يجب أن تكون نسبة الفيديو العمودية 9:16.",
        )
    if not 3 <= duration <= 90:
        raise LivePublishError(
            "instagram_reel_duration_invalid",
            "مدة Reel غير مناسبة؛ يجب أن تكون بين 3 و90 ثانية.",
        )


async def _publish_facebook_live(
    *,
    account: Mapping[str, Any],
    access_token: str,
    post_type: str,
    caption: str,
    media_url: str | None,
    http: httpx.AsyncClient,
    link_url: str | None = None,
) -> dict[str, Any]:
    page_id = str(account.get("external_account_id") or "").strip()
    if not page_id:
        raise LivePublishError("missing_page_id", "معرّف صفحة Facebook غير متوفر.")

    ver = _graph_version()
    ptype = (post_type or "text").strip().lower()
    if ptype not in ALLOWED_FB_TYPES:
        raise LivePublishError("invalid_facebook_type", "نوع منشور Facebook غير صالح.")

    identity = await verify_facebook_page_identity(access_token, ver, page_id, client=http)
    if identity.get("status") != "verified" or str(identity.get("external_account_id") or "") != page_id:
        raise LivePublishError(
            "facebook_token_identity_mismatch",
            "تعذّر التحقق من تطابق رمز الوصول مع صفحة Facebook المختارة عبر Meta Graph API؛ أُوقف النشر احترازياً.",
            status_code=403,
        )

    if ptype == "text":
        endpoint = f"https://graph.facebook.com/{ver}/{page_id}/feed"
        data = {"message": caption, "access_token": access_token}
        if link_url:
            data["link"] = link_url
    elif ptype == "photo":
        if not media_url:
            raise LivePublishError("missing_media_url", "منشور الصورة على Facebook يحتاج ملف صورة.")
        endpoint = f"https://graph.facebook.com/{ver}/{page_id}/photos"
        data = {"url": media_url, "caption": caption, "access_token": access_token}
    elif ptype == "reel":
        if not media_url:
            raise LivePublishError("missing_media_url", "نشر Reel على Facebook يحتاج ملف فيديو.")
        start_resp = await http.post(
            f"https://graph.facebook.com/{ver}/{page_id}/video_reels",
            data={"upload_phase": "start", "access_token": access_token},
        )
        if start_resp.status_code >= 400:
            return {
                "platform": "facebook",
                "status": "failed",
                "external_id": None,
                "url": None,
                "error_code": f"facebook_reel_start_http_{start_resp.status_code}",
                "detail": "تعذّر بدء جلسة رفع Facebook Reel.",
            }
        start_data = start_resp.json() or {}
        video_id = str(start_data.get("video_id") or "").strip()
        upload_url = str(start_data.get("upload_url") or f"https://rupload.facebook.com/video-upload/{ver}/{video_id}").strip()
        if not video_id:
            return {
                "platform": "facebook",
                "status": "failed",
                "external_id": None,
                "url": None,
                "error_code": "facebook_reel_missing_video_id",
                "detail": "لم يُرجِع Facebook معرّف فيديو لبدء رفع الـ Reel.",
            }
        up_resp = await http.post(
            upload_url,
            headers={"Authorization": f"OAuth {access_token}", "file_url": media_url},
        )
        if up_resp.status_code >= 400:
            return {
                "platform": "facebook",
                "status": "failed",
                "external_id": video_id,
                "url": None,
                "error_code": f"facebook_reel_upload_http_{up_resp.status_code}",
                "detail": "فشل نقل ملف الفيديو إلى Facebook Reels.",
            }
        finish_resp = await http.post(
            f"https://graph.facebook.com/{ver}/{page_id}/video_reels",
            data={
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "PUBLISHED",
                "description": caption,
                "access_token": access_token,
            },
        )
        if finish_resp.status_code >= 400:
            return {
                "platform": "facebook",
                "status": "failed",
                "external_id": video_id,
                "url": None,
                "error_code": f"facebook_reel_finish_http_{finish_resp.status_code}",
                "detail": "تعذّر إنهاء نشر Facebook Reel.",
            }
        return {
            "platform": "facebook",
            "status": "published",
            "external_id": video_id,
            "url": f"https://www.facebook.com/reel/{video_id}",
            "error_code": None,
            "detail": "تم نشر Reel بنجاح على صفحة Facebook.",
        }
    else:
        if not media_url:
            raise LivePublishError("missing_media_url", "منشور الفيديو على Facebook يحتاج ملف فيديو.")
        endpoint = f"https://graph.facebook.com/{ver}/{page_id}/videos"
        data = {"file_url": media_url, "description": caption, "access_token": access_token}

    resp = await http.post(endpoint, data=data)
    if resp.status_code >= 400:
        err_msg = "رفض Facebook طلب النشر."
        err_code = f"facebook_http_{resp.status_code}"
        try:
            body = resp.json()
            err = body.get("error") or {}
            if err.get("code"):
                err_code = f"facebook_error_{err['code']}"
            if err.get("message"):
                err_msg = str(err["message"])[:240]
        except ValueError:
            pass
        return {
            "platform": "facebook",
            "status": "failed",
            "external_id": None,
            "url": None,
            "error_code": err_code,
            "detail": err_msg,
        }

    payload = resp.json() or {}
    post_id = str(payload.get("post_id") or payload.get("id") or "")
    url = f"https://www.facebook.com/{post_id}" if post_id else None
    return {
        "platform": "facebook",
        "status": "published",
        "external_id": post_id or None,
        "url": url,
        "error_code": None,
        "detail": "تم النشر بنجاح على صفحة Facebook.",
    }


async def _publish_instagram_live(
    *,
    account: Mapping[str, Any],
    access_token: str,
    post_type: str,
    caption: str,
    media_url: str | None,
    http: httpx.AsyncClient,
    max_poll_attempts: int = 24,
    poll_interval_seconds: float = 5.0,
) -> dict[str, Any]:
    ig_user_id = str(account.get("external_account_id") or "").strip()
    if not ig_user_id:
        raise LivePublishError("missing_instagram_id", "معرّف حساب Instagram غير متوفر.")
    if not media_url:
        raise LivePublishError("missing_media_url", "النشر على Instagram يتطلب صورة أو فيديو.")

    ptype = (post_type or "reel").strip().lower()
    if ptype not in ALLOWED_IG_TYPES:
        raise LivePublishError("invalid_instagram_type", "نوع منشور Instagram غير صالح.")

    ver = _graph_version()
    identity = await verify_instagram_account_identity(access_token, ver, ig_user_id, client=http)
    if identity.get("status") != "verified" or str(identity.get("external_account_id") or "") != ig_user_id:
        raise LivePublishError(
            "instagram_token_identity_mismatch",
            "تعذّر التحقق من تطابق رمز الوصول مع حساب Instagram المختار عبر Meta Graph API؛ أُوقف النشر احترازياً.",
            status_code=403,
        )
    create_url = f"https://graph.facebook.com/{ver}/{ig_user_id}/media"
    create_data: dict[str, str] = {"caption": caption, "access_token": access_token}
    if ptype == "image":
        create_data["image_url"] = media_url
    else:
        create_data["media_type"] = "REELS"
        create_data["video_url"] = media_url

    create_resp = await http.post(create_url, data=create_data)
    if create_resp.status_code >= 400:
        err_msg = "رفض Instagram إنشاء حاوية الوسائط."
        err_code = f"instagram_http_{create_resp.status_code}"
        try:
            err = (create_resp.json() or {}).get("error") or {}
            if err.get("code"):
                err_code = f"instagram_error_{err['code']}"
            if err.get("message"):
                err_msg = str(err["message"])[:240]
        except ValueError:
            pass
        return {
            "platform": "instagram",
            "status": "failed",
            "external_id": None,
            "url": None,
            "error_code": err_code,
            "detail": err_msg,
        }

    creation_id = str((create_resp.json() or {}).get("id") or "")
    if not creation_id:
        return {
            "platform": "instagram",
            "status": "failed",
            "external_id": None,
            "url": None,
            "error_code": "instagram_missing_creation_id",
            "detail": "لم يُرجع Instagram معرّف حاوية النشر.",
        }

    container_ready = (ptype == "image")
    last_container_status = "NOT_CHECKED" if ptype == "image" else "IN_PROGRESS"
    if ptype != "image":
        for attempt in range(max(1, max_poll_attempts)):
            status_resp = await http.get(
                f"https://graph.facebook.com/{ver}/{creation_id}",
                params={"fields": "status_code,status", "access_token": access_token},
            )
            if status_resp.status_code < 400:
                status_body = status_resp.json() or {}
                code = str(status_body.get("status_code") or "").upper()
                last_container_status = code or "UNKNOWN"
                if code == "FINISHED":
                    container_ready = True
                    break
                if code in {"ERROR", "EXPIRED"}:
                    return {
                        "platform": "instagram",
                        "status": "failed",
                        "external_id": None,
                        "url": None,
                        "error_code": f"instagram_container_{code.lower()}",
                        "detail": f"فشلت معالجة حاوية Instagram (الحالة الأخيرة: {code}).",
                    }
            else:
                last_container_status = f"HTTP_{status_resp.status_code}"
            if poll_interval_seconds > 0:
                await asyncio.sleep(poll_interval_seconds)

    if not container_ready:
        return {
            "platform": "instagram",
            "status": "failed",
            "external_id": None,
            "url": None,
            "error_code": "instagram_container_timeout",
            "detail": (
                f"انتهت مهلة معالجة فيديو Instagram دون وصول الحاوية إلى FINISHED "
                f"(آخر حالة: {last_container_status}). يُفضّل استخدام فيديو عمودي "
                "بنسبة 9:16 ثم إعادة المحاولة."
            ),
        }

    publish_resp = await http.post(
        f"https://graph.facebook.com/{ver}/{ig_user_id}/media_publish",
        data={"creation_id": creation_id, "access_token": access_token},
    )
    if publish_resp.status_code >= 400:
        err_msg = "رفض Instagram إتمام النشر."
        err_code = f"instagram_publish_http_{publish_resp.status_code}"
        try:
            err = (publish_resp.json() or {}).get("error") or {}
            if err.get("code"):
                err_code = f"instagram_error_{err['code']}"
            if err.get("message"):
                err_msg = str(err["message"])[:240]
        except ValueError:
            pass
        return {
            "platform": "instagram",
            "status": "failed",
            "external_id": None,
            "url": None,
            "error_code": err_code,
            "detail": err_msg,
        }

    media_id = str((publish_resp.json() or {}).get("id") or "")
    permalink = None
    if media_id:
        meta_resp = await http.get(
            f"https://graph.facebook.com/{ver}/{media_id}",
            params={"fields": "permalink", "access_token": access_token},
        )
        if meta_resp.status_code < 400:
            permalink = (meta_resp.json() or {}).get("permalink")

    return {
        "platform": "instagram",
        "status": "published",
        "external_id": media_id or None,
        "url": permalink,
        "error_code": None,
        "detail": "تم النشر بنجاح على حساب Instagram.",
    }


async def execute_live_publish_now(
    *,
    supabase: Any,
    owner_user_id: str,
    platforms: Sequence[str],
    title: str,
    caption: str,
    media_asset_id: str | None = None,
    facebook_post_type: str = "video",
    instagram_post_type: str = "reel",
    youtube_privacy_status: str = "private",
    facebook_page_id: str | None = None,
    instagram_account_id: str | None = None,
    confirm_live: bool = False,
    idempotency_key: str | None = None,
    platform_texts: Mapping[str, str] | None = None,
    youtube_tags: Sequence[str] | None = None,
    facebook_link_url: str | None = None,
    allowed_owner_ids: Sequence[str] | None = None,
    vault: TokenVault | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Execute explicit owner-confirmed live publishing across requested platforms.

    ``caption`` is the text for every platform. ``platform_texts`` may override it per
    platform (the editor's per-platform copies); ``youtube_tags`` and
    ``facebook_link_url`` (text posts only) are optional.
    """
    owner_id = verify_owner_authorized(owner_user_id, allowed_owner_ids=allowed_owner_ids)
    if confirm_live is not True:
        raise LivePublishError(
            "confirmation_required",
            "يجب تأكيد النشر الحي صراحةً قبل إرسال المحتوى للمنصات.",
            status_code=400,
        )

    normalized_platforms = [str(p).strip().lower() for p in platforms if str(p).strip()]
    normalized_platforms = [p for p in normalized_platforms if p in ALLOWED_PLATFORMS]
    if not normalized_platforms:
        raise LivePublishError("no_platforms_selected", "اختر منصة واحدة على الأقل للنشر.", status_code=400)

    yt_privacy = str(youtube_privacy_status or "private").strip().lower()
    if yt_privacy not in ALLOWED_YOUTUBE_PRIVACY:
        raise LivePublishError("invalid_youtube_privacy", "خصوصية YouTube يجب أن تكون private أو unlisted أو public.")

    target_facebook_page_id = str(facebook_page_id or "").strip() or None
    target_instagram_account_id = str(instagram_account_id or "").strip() or None

    if "facebook" in normalized_platforms and not target_facebook_page_id:
        raise LivePublishError(
            "facebook_page_id_required",
            "يجب تحديد معرّف صفحة Facebook المستهدفة قبل النشر.",
            status_code=400,
        )
    if "instagram" in normalized_platforms and not target_instagram_account_id:
        raise LivePublishError(
            "instagram_account_id_required",
            "يجب تحديد معرّف حساب Instagram المستهدف قبل النشر.",
            status_code=400,
        )

    if any(platform in ("facebook", "instagram") for platform in normalized_platforms):
        # Resolve the Graph API version before reserving the idempotency key or
        # touching storage, so a server misconfiguration never burns a publish attempt.
        _graph_version()

    # Per-platform text: the editor's copy when given, otherwise the shared caption.
    overrides = {
        str(key).strip().lower(): str(value).strip()
        for key, value in (platform_texts or {}).items()
        if isinstance(value, str) and value.strip()
    }
    texts = {platform: overrides.get(platform) or (caption or "").strip() for platform in normalized_platforms}
    tags = [str(tag).strip() for tag in (youtube_tags or []) if isinstance(tag, str) and tag.strip()]
    link_url = (facebook_link_url or "").strip() or None

    # Reject what a platform would refuse before any platform is called, so one bad
    # field cannot leave the request half published.
    if "instagram" in normalized_platforms and len(texts["instagram"]) > 2200:
        raise LivePublishError("instagram_caption_too_long", "نص Instagram يتجاوز 2200 حرف.")
    if "youtube" in normalized_platforms:
        if len(texts["youtube"]) > 5000:
            raise LivePublishError("youtube_description_too_long", "وصف YouTube يتجاوز 5000 حرف.")
        if sum(len(tag) for tag in tags) > 500:
            raise LivePublishError("youtube_tags_too_long", "مجموع أطوال الكلمات المفتاحية لـYouTube يتجاوز 500 حرف.")
    if link_url is not None:
        if not _safe_https_url(link_url) or len(link_url) > 2048:
            raise LivePublishError("facebook_link_invalid", "رابط Facebook يجب أن يكون رابط HTTPS صالحاً.")
        if "facebook" not in normalized_platforms or (facebook_post_type or "").strip().lower() != "text":
            link_url = None
    if (
        "facebook" in normalized_platforms
        and (facebook_post_type or "").strip().lower() == "text"
        and not texts["facebook"]
        and not link_url
    ):
        raise LivePublishError("facebook_text_required", "المنشور النصي على Facebook يحتاج نصاً أو رابطاً.")

    extra_parts = {
        "texts": {platform: text for platform, text in sorted(texts.items()) if platform in overrides},
        "youtube_tags": tags if "youtube" in normalized_platforms else [],
        "facebook_link_url": link_url or "",
        "facebook_page_id": target_facebook_page_id or "",
        "instagram_account_id": target_instagram_account_id or "",
    }
    fingerprint_extra = (
        json.dumps(extra_parts, ensure_ascii=False, sort_keys=True)
        if (
            extra_parts["texts"]
            or extra_parts["youtube_tags"]
            or extra_parts["facebook_link_url"]
            or extra_parts["facebook_page_id"]
            or extra_parts["instagram_account_id"]
        )
        else ""
    )

    idem_key = _build_idempotency_key(
        owner_id=owner_id,
        platforms=normalized_platforms,
        title=title,
        caption=caption,
        media_asset_id=media_asset_id,
        facebook_post_type=facebook_post_type,
        instagram_post_type=instagram_post_type,
        youtube_privacy_status=yt_privacy,
        explicit_key=idempotency_key,
        extra=fingerprint_extra,
    )
    request_fingerprint = _build_idempotency_key(
        owner_id=owner_id,
        platforms=normalized_platforms,
        title=title,
        caption=caption,
        media_asset_id=media_asset_id,
        facebook_post_type=facebook_post_type,
        instagram_post_type=instagram_post_type,
        youtube_privacy_status=yt_privacy,
        explicit_key=None,
        extra=fingerprint_extra,
    )
    token_vault = vault or TokenVault()
    media_asset: dict[str, Any] | None = None
    media_url: str | None = None
    media_bytes: bytes | None = None
    mime_type = "video/mp4"

    if media_asset_id:
        media_asset = _fetch_media_asset(supabase, owner_id, str(media_asset_id))
        storage_path = str(media_asset.get("storage_path") or "")
        mime_type = str(media_asset.get("mime_type") or "video/mp4")
        if any(p in normalized_platforms for p in ("facebook", "instagram")):
            media_url = _create_signed_media_url(supabase, storage_path)
        if "youtube" in normalized_platforms or (
            "instagram" in normalized_platforms and instagram_post_type.strip().lower() == "reel"
        ):
            media_bytes = _download_media_bytes(supabase, storage_path)
    elif "instagram" in normalized_platforms and instagram_post_type.strip().lower() == "reel":
        raise LivePublishError("missing_media_url", "نشر Instagram Reel يتطلب ملف فيديو.")

    # Validate Reels before opening any Meta publishing request, including mixed-platform requests.
    if "instagram" in normalized_platforms and instagram_post_type.strip().lower() == "reel":
        if mime_type != "video/mp4":
            raise LivePublishError("instagram_media_invalid", "يجب أن يكون ملف Reel بصيغة MP4.")
        _validate_instagram_reel_media(media_bytes or b"")

    prior_result = _claim_durable_publish(supabase, owner_id, idem_key, request_fingerprint)
    if prior_result is not None:
        return prior_result


    async def run_all(http: httpx.AsyncClient) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for platform in normalized_platforms:
            try:
                expected_id = (
                    target_facebook_page_id
                    if platform == "facebook"
                    else target_instagram_account_id
                    if platform == "instagram"
                    else None
                )
                account = _fetch_connected_account(
                    supabase, owner_id, platform, expected_account_id=expected_id
                )

                if platform == "youtube":
                    access_token = await ensure_fresh_youtube_access_token(
                        supabase=supabase,
                        vault=token_vault,
                        connection=account,
                        owner_user_id=owner_id,
                        client=http,
                        require_refresh_token=True,
                    )
                    publisher = YouTubePublisher(lambda tok=access_token: tok, execution_mode="live")
                    yt_res = await publisher.publish_video(
                        payload={
                            "title": (title or texts["youtube"] or "HT Studio").strip()[:100],
                            "description": texts["youtube"],
                            "privacy_status": yt_privacy,
                            "tags": tags,
                        },
                        video_bytes=media_bytes,
                        mime_type=mime_type,
                        user_confirmed=True,
                        client=http,
                    )
                    results.append(
                        {
                            "platform": "youtube",
                            "status": "published",
                            "external_id": yt_res.get("external_id"),
                            "url": yt_res.get("url"),
                            "privacy_status": yt_res.get("privacy_status"),
                            "error_code": None,
                            "detail": f"تم الرفع بنجاح إلى YouTube ({yt_res.get('privacy_status')}).",
                        }
                    )
                elif platform == "facebook":
                    results.append(
                        await _publish_facebook_live(
                            account=account,
                            access_token=token_vault.decrypt(account["access_token_ciphertext"]),
                            post_type=facebook_post_type,
                            caption=texts["facebook"],
                            media_url=media_url,
                            http=http,
                            link_url=link_url,
                        )
                    )
                elif platform == "instagram":
                    results.append(
                        await _publish_instagram_live(
                            account=account,
                            access_token=token_vault.decrypt(account["access_token_ciphertext"]),
                            post_type=instagram_post_type,
                            caption=texts["instagram"],
                            media_url=media_url,
                            http=http,
                        )
                    )
            except (LivePublishError, YouTubePublishError, YouTubeTokenRefreshError) as exc:
                results.append(
                    {
                        "platform": platform,
                        "status": "failed",
                        "external_id": None,
                        "url": None,
                        "error_code": getattr(exc, "error_code", type(exc).__name__),
                        "detail": str(exc),
                    }
                )
            except Exception as exc:
                logger.error("Unexpected live publish error on %s: %s", platform, type(exc).__name__)
                results.append(
                    {
                        "platform": platform,
                        "status": "failed",
                        "external_id": None,
                        "url": None,
                        "error_code": "unexpected_error",
                        "detail": "حدث خطأ غير متوقع أثناء النشر على هذه المنصة.",
                    }
                )
        return results

    try:
        if http_client is not None:
            platform_results = await run_all(http_client)
        else:
            async with httpx.AsyncClient(timeout=120.0) as http:
                platform_results = await run_all(http)
    except Exception:
        _complete_durable_publish(supabase, owner_id, idem_key, "uncertain")
        raise

    published_count = sum(1 for r in platform_results if r["status"] == "published")
    failed_count = sum(1 for r in platform_results if r["status"] != "published")
    overall = "published" if failed_count == 0 else ("partial" if published_count > 0 else "failed")
    result_payload = {
        "status": overall,
        "published_count": published_count,
        "failed_count": failed_count,
        "duplicate_prevented": False,
        "idempotency_key": idem_key,
        "results": platform_results,
    }
    _complete_durable_publish(supabase, owner_id, idem_key, "completed", result_payload)
    return result_payload
