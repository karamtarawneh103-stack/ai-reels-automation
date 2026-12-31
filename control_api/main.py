"""HT STUDIO CONTROL API.

Owner-only studio API: account status, content library, drafts and approvals,
automation schedules, and confirmed live publishing. Platform credentials
remain server-side.
"""
from __future__ import annotations

import logging
import hashlib
import json
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any
from pathlib import Path

from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
import httpx
from supabase import Client, create_client

from .oauth_providers import build_authorization_url, exchange_authorization_code, load_provider_config
from .oauth_state import consume_oauth_state, hash_oauth_state, issue_oauth_state
from .provider_verification import verify_instagram_unified_assets, verify_meta_assets, verify_youtube_identity
from .content_utils import normalize_post_metrics, strip_legacy_credits
from .emergency_stop import EmergencyStopError, pause_all_schedules
from . import growth_analytics, scheduler_tick
from .live_publish import LivePublishError, execute_live_publish_now
from .meta_graph import configured_graph_version
from .token_vault import TokenVault
from .youtube_auth import YouTubeTokenRefreshError, ensure_fresh_youtube_access_token
from .account_verification import invalidate_verification_cache, verify_account_connection
from .preflight import build_platform_capabilities, evaluate_studio_preflight
from .studio_models import (
    StudioPostPayload,
    StudioDraftUpsert,
    StudioApprovalDecision,
    StudioAutomationScheduleUpdate,
)
from .studio_simulation import build_studio_simulation
from .studio_repository import SupabaseStudioRepository
from .studio_ai_program_routes import build_studio_ai_program_router
from .studio_fingerprint import canonical_payload_fingerprint
from .schedule_timezone import (
    ScheduleTimezoneError,
    ensure_no_seasonal_offset,
)
from .media_probe import MediaProbeError, probe_signed_url, public_properties
from .security import SlidingWindowRateLimiter, rate_limit_rule_for_request
from .runtime_health import build_account_health, build_scheduler_health
from .studio_media import (
    StudioMediaUploadRequest,
    classify_storage_remove_result,
    has_valid_media_signature,
    is_storage_remove_not_found_exception,
)

logger = logging.getLogger(__name__)

MAX_CUSTOM_SCHEDULE_SLOTS = 5


def _is_approved_meta_account(platform: str, external_account_id: object) -> bool:
    """Validate that Meta account rows carry a non-empty external account ID.

    Owner scoping is enforced by Supabase queries and publish-time identity checks;
    accounts are dynamically selectable rather than pinned to hardcoded IDs.
    """
    account_id = str(external_account_id or "").strip()
    if platform in {"facebook", "instagram"}:
        return bool(account_id)
    return True


def _normalize_custom_schedule_slots(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Deduplicate custom HH:MM slots and merge their weekday selections.
    merged: dict[str, set[int]] = {}
    for slot in slots:
        local_time = str(slot.get("local_time") or "")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", local_time):
            raise ValueError("أدخل التوقيت بصيغة HH:MM صحيحة.")
        weekdays = slot.get("weekdays")
        if not isinstance(weekdays, list) or not weekdays or any(
            type(day) is not int or day < 0 or day > 6 for day in weekdays
        ):
            raise ValueError("أيام الجدولة غير صالحة.")
        merged.setdefault(local_time, set()).update(weekdays)
    if len(merged) > MAX_CUSTOM_SCHEDULE_SLOTS:
        raise ValueError(f"الحد الأقصى هو {MAX_CUSTOM_SCHEDULE_SLOTS} أوقات لكل هدف.")
    return [
        {"local_time": local_time, "weekdays": sorted(days)}
        for local_time, days in sorted(merged.items())
    ]


def _compute_next_run_safe(
    slots: list[dict[str, Any]],
    tz_name: str,
    now: datetime,
) -> datetime:
    # Compute the next UTC slot, tolerating missing tzdata for Asia/Amman.
    if now.tzinfo is None or now.utcoffset() is None:
        raise ScheduleTimezoneError("Current time must be timezone-aware.")
    try:
        zone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        if tz_name != "Asia/Amman":
            raise ScheduleTimezoneError("Unknown IANA timezone.") from None
        zone = timezone(timedelta(hours=3))

    if not slots:
        raise ScheduleTimezoneError("At least one schedule slot is required.")
    local_now = now.astimezone(zone)
    candidates: list[datetime] = []
    for slot in slots:
        if not isinstance(slot, dict):
            raise ScheduleTimezoneError("Each schedule slot must be an object.")
        raw_time = slot.get("local_time")
        if not isinstance(raw_time, str) or not re.fullmatch(
            r"(?:[0-9]|[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?", raw_time
        ):
            raise ScheduleTimezoneError("Schedule times must use H:MM, HH:MM, or HH:MM:SS.")
        parts = [int(part) for part in raw_time.split(":")]
        parsed_time = datetime.min.replace(
            hour=parts[0], minute=parts[1], second=parts[2] if len(parts) == 3 else 0
        ).time()
        weekdays = slot.get("weekdays")
        if not isinstance(weekdays, (list, tuple)) or not weekdays:
            raise ScheduleTimezoneError("Each schedule slot requires weekdays.")
        if any(type(day) is not int or day < 0 or day > 6 for day in weekdays):
            raise ScheduleTimezoneError("Weekdays must use Monday=0 through Sunday=6.")
        for offset in range(0, 9):
            day = local_now.date() + timedelta(days=offset)
            if day.weekday() not in weekdays:
                continue
            candidate = datetime.combine(day, parsed_time, tzinfo=zone)
            if candidate > local_now:
                candidates.append(candidate.astimezone(timezone.utc))
                break
    if not candidates:
        raise ScheduleTimezoneError("No next schedule occurrence could be calculated.")
    return min(candidates)

def _api_docs_enabled() -> bool:
    """Interactive API docs are off unless a deployment opts in explicitly."""
    return os.getenv("HT_STUDIO_ENABLE_API_DOCS", "").strip().lower() in {"1", "true", "yes"}


app = FastAPI(
    title="HT STUDIO CONTROL API",
    version="0.4.0",
    description=(
        "Authenticated, owner-scoped studio API for YouTube, Facebook Pages, and Instagram: "
        "account status and read-only verification, content library, drafts, approvals, "
        "automation schedules, and owner-confirmed live publishing."
    ),
    # The route map is not public: /api/docs and /openapi.json stay disabled in
    # production and are served only when HT_STUDIO_ENABLE_API_DOCS is set.
    docs_url="/api/docs" if _api_docs_enabled() else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _api_docs_enabled() else None,
)


_rate_limiter = SlidingWindowRateLimiter()

# The dashboard loads scripts only from this origin. Supabase Auth and Storage are
# the only browser-side API connections; profile images and signed media may be
# delivered from provider/CDN HTTPS hosts. Inline JavaScript remains disallowed.
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "script-src 'self'; "
    "style-src 'self' https://fonts.googleapis.com; "
    "style-src-attr 'unsafe-inline'; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob: https:; "
    "media-src 'self' blob: https:; "
    "connect-src 'self' https://tegpimletlqpubxkzqap.supabase.co "
    "wss://tegpimletlqpubxkzqap.supabase.co; "
    "frame-src 'self'; "
    "upgrade-insecure-requests"
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Apply browser security headers and conservative limits to sensitive write routes."""
    rule = rate_limit_rule_for_request(request.method, request.url.path)
    response = None
    if rule is not None:
        # Use the ASGI client's address, not the user-controlled X-Forwarded-For header.
        client_ip = request.client.host if request.client and request.client.host else "unknown"
        decision = _rate_limiter.check(
            f"{rule.name}:{client_ip}",
            limit=rule.limit,
            window_seconds=rule.window_seconds,
        )
        if not decision.allowed:
            response = JSONResponse(
                {"detail": rule.detail, "error_code": "rate_limit_exceeded"},
                status_code=429,
                headers={
                    "Retry-After": str(decision.retry_after),
                    "X-RateLimit-Limit": str(rule.limit),
                    "X-RateLimit-Remaining": "0",
                },
            )

    if response is None:
        response = await call_next(request)

    response.headers.setdefault("Content-Security-Policy", _CONTENT_SECURITY_POLICY)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.url.path.startswith("/static/vendor/") and response.status_code == 200:
        # Vendored libraries carry their version in the file name, so they never change in place.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def get_allowed_owner_ids() -> set[str]:
    """Return the configured owner allowlist; fail closed on missing or malformed values."""
    raw_value = os.getenv("HT_STUDIO_ALLOWED_USER_IDS", "")
    entries = [entry.strip() for entry in raw_value.split(",") if entry.strip()]
    if not entries:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner access control is not configured.",
        )
    try:
        normalized = {str(uuid.UUID(entry)) for entry in entries}
    except (ValueError, AttributeError, TypeError) as exc:
        logger.error("Owner allowlist configuration is invalid.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner access control is unavailable.",
        ) from exc
    if not normalized:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner access control is not configured.",
        )
    return normalized


def normalize_auth_user_id(value: Any) -> str:
    """Normalize a Supabase Auth UUID for exact allowlist comparison."""
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return ""


# One server-side client per process. Building a client and opening fresh TLS
# connections for every request dominated response time on a small instance; a
# shared client keeps its connections warm. It is only ever used with the service
# key and an explicit bearer token per call, so it holds no per-user state.
_supabase_client: Client | None = None
_supabase_client_config: tuple[str, str] | None = None
_supabase_client_lock = threading.Lock()


def get_supabase_client() -> Client:
    """Return the shared server-side Supabase client; never return its credentials."""
    global _supabase_client, _supabase_client_config
    url = os.getenv("SUPABASE_URL", "").strip()
    service_key = (
        os.getenv("SUPABASE_SERVICE_KEY", "").strip()
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    )
    if not url or not service_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account service is not configured.",
        )
    config = (url, hashlib.sha256(service_key.encode("utf-8")).hexdigest())
    client = _supabase_client
    if client is not None and _supabase_client_config == config:
        return client
    with _supabase_client_lock:
        if _supabase_client is not None and _supabase_client_config == config:
            return _supabase_client
        try:
            client = create_client(url, service_key)
        except Exception as exc:
            logger.error("Supabase client initialization failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account service is unavailable.",
            ) from exc
        _supabase_client, _supabase_client_config = client, config
        return client


def _auth_service_failed(exc: Exception) -> bool:
    """True when Supabase Auth itself failed, as opposed to rejecting the token."""
    if isinstance(exc, httpx.TransportError) or type(exc).__name__ == "AuthRetryableError":
        return True
    status_code = getattr(exc, "status", None)
    return isinstance(status_code, int) and (status_code == 429 or status_code >= 500)


def get_authenticated_context(request: Request) -> tuple[Any, Client]:
    """Authenticate first, then return the user and server-side DB client."""
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    supabase = get_supabase_client()
    try:
        result = supabase.auth.get_user(token.strip())
        user = getattr(result, "user", None)
        if user is None or not getattr(user, "id", None):
            raise ValueError("Supabase Auth returned no user")
        allowed_owner_ids = get_allowed_owner_ids()
        if normalize_auth_user_id(user.id) not in allowed_owner_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This account is not authorized to access HT STUDIO.",
            )
        return user, supabase
    except HTTPException:
        raise
    except Exception as exc:
        if _auth_service_failed(exc):
            logger.warning("Supabase Auth is unavailable: %s", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="تعذر التحقق من الجلسة الآن. أعد المحاولة بعد لحظات.",
                headers={"Retry-After": "2"},
            ) from exc
        logger.warning("Supabase access-token validation failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


app.include_router(build_studio_ai_program_router(get_authenticated_context))

@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    """Serve the browser-based HT STUDIO control dashboard."""
    return FileResponse(
        Path(__file__).with_name("dashboard.html"),
        media_type="text/html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> FileResponse:
    """Serve the HT STUDIO mark for browsers that request the legacy icon path."""
    return FileResponse(
        STATIC_DIR / "assets" / "favicon.svg",
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    """Return process liveness without exposing configuration or secrets."""
    return {
        "status": "ok",
        "service": "ht-studio-control-api",
        "mode": "publishing",
    }


@app.get("/api/v1/connections", tags=["connections"])
def list_connections(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """List only the authenticated user's platform connections.

    Token ciphertext and arbitrary metadata are intentionally excluded.
    """
    user, supabase = context
    try:
        result = (
            supabase.table("platform_connections")
            .select(
                "id,platform,external_account_id,account_name,connection_status,"
                "token_expires_at,granted_scopes,last_verified_at,last_error_code,"
                "created_at,updated_at"
            )
            .eq("owner_user_id", user.id)
            .order("created_at", desc=True)
            .execute()
        )
        rows = getattr(result, "data", None) or []
        visible_rows = [row for row in rows if row.get("platform") not in {"facebook", "instagram"} or _is_approved_meta_account(str(row.get("platform") or ""), row.get("external_account_id"))]
        return {"connections": visible_rows, "count": len(visible_rows)}
    except Exception as exc:
        logger.error(
            "Owner-scoped connection lookup failed: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to load account connections.",
        ) from exc




@app.get("/api/v1/studio/runtime-health", tags=["studio-runtime"])
def get_studio_runtime_health(
    response: Response,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Return owner-scoped account status and the last database scheduler wake-up."""
    user, supabase = context
    owner_id = str(user.id)
    response.headers["Cache-Control"] = "private, no-store"
    try:
        repository = SupabaseStudioRepository(supabase)
        schedules = repository.list_schedules(owner_id)
        publish_jobs = repository.list_publish_jobs(owner_id, 200)
        connection_result = (
            supabase.table("platform_connections")
            .select(
                "platform,external_account_id,account_name,connection_status,"
                "last_verified_at,last_error_code,created_at"
            )
            .eq("owner_user_id", owner_id)
            .order("created_at", desc=True)
            .execute()
        )
        connection_rows = [
            row for row in (getattr(connection_result, "data", None) or [])
            if row.get("platform") not in {"facebook", "instagram"}
            or _is_approved_meta_account(
                str(row.get("platform") or ""),
                row.get("external_account_id"),
            )
        ]

        tick_log_available = True
        latest_tick = None
        try:
            tick_result = (
                supabase.table("studio_scheduler_ticks")
                .select("created_at,reason,received_at,finished_at,outcome")
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            tick_rows = getattr(tick_result, "data", None) or []
            latest_tick = tick_rows[0] if tick_rows and isinstance(tick_rows[0], dict) else None
        except Exception as exc:
            tick_log_available = False
            logger.warning("Runtime health could not read scheduler ticks: %s", type(exc).__name__)

        accounts = build_account_health(connection_rows)
        scheduler = build_scheduler_health(
            schedules,
            publish_jobs,
            latest_tick,
            tick_log_available=tick_log_available,
        )
        account_attention = [item for item in accounts if item["status"] != "connected"]
        overall_status = (
            "warning"
            if scheduler["warning"] or account_attention
            else "ok"
        )
        return {
            "status": overall_status,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "scheduler": scheduler,
            "accounts": accounts,
            "account_attention_count": len(account_attention),
        }
    except Exception as exc:
        logger.error("Studio runtime health failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="تعذر تحميل مؤشر صحة التشغيل حالياً.",
        ) from exc


@app.post("/api/v1/accounts/{platform}/verify", tags=["connections"])
async def verify_platform_connection(
    platform: str,
    response: Response,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Verify one saved provider connection only when the owner explicitly requests it."""
    response.headers["Cache-Control"] = "private, no-store"
    user, supabase = context
    return await verify_account_connection(user.id, platform, supabase)


@app.delete("/api/v1/connections/{connection_id}", tags=["connections"])
async def disconnect_connection(
    connection_id: str,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Disconnect only the authenticated user's selected connection; retain an audit row."""
    user, supabase = context
    try:
        result = (
            supabase.table("platform_connections")
            .update({
                "connection_status": "revoked",
                "access_token_ciphertext": None,
                "refresh_token_ciphertext": None,
                "last_error_code": "user_disconnected",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
            .eq("id", connection_id)
            .eq("owner_user_id", user.id)
            .eq("connection_status", "connected")
            .execute()
        )
        rows = getattr(result, "data", None) or []
        if not rows:
            raise HTTPException(status_code=404, detail="الاتصال غير موجود أو سبق إلغاء ربطه.")
        invalidate_verification_cache(user.id)
        return {"success": True, "connection_id": connection_id, "status": "revoked"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Connection disconnect failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر إلغاء الربط حالياً.") from exc


@app.get("/api/v1/platform-stats", tags=["statistics"])
async def get_platform_stats(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Fetch only provider-exposed, real account counters; missing permissions stay explicit."""
    user, supabase = context
    try:
        result = await run_in_threadpool(
            lambda: supabase.table("platform_connections")
            .select("id,platform,external_account_id,account_name,access_token_ciphertext")
            .eq("owner_user_id", user.id)
            .eq("connection_status", "connected")
            .in_("platform", ["facebook", "instagram"])
            .execute()
        )
        connections = getattr(result, "data", None) or []
    except Exception as exc:
        logger.error("Platform stats connection lookup failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تحميل الاتصالات.") from exc

    version = configured_graph_version()
    stats: dict[str, Any] = {}
    async with httpx.AsyncClient(timeout=20.0) as http:
        for connection in connections:
            platform = connection.get("platform")
            account_id = str(connection.get("external_account_id") or "")
            if platform in {"facebook", "instagram"} and not _is_approved_meta_account(str(platform), account_id):
                continue
            if version is None:
                stats[platform] = {"status": "unavailable", "reason": "meta_graph_version_not_configured"}
                continue
            try:
                token = TokenVault().decrypt(str(connection.get("access_token_ciphertext") or ""))
                fields = "name,fan_count,followers_count,picture{url}" if platform == "facebook" else "username,followers_count,follows_count,media_count,profile_picture_url"
                response = await http.get(
                    f"https://graph.facebook.com/{version}/{account_id}",
                    params={"fields": fields},
                    headers={"Authorization": f"Bearer {token}"},
                )
                if response.status_code >= 400:
                    state = "reauthorization_required" if response.status_code in (401, 403) else "provider_error"
                    stats[platform] = {"status": state}
                    continue
                payload = response.json()
                stats[platform] = {
                    "status": "available",
                    "name": payload.get("name") or payload.get("username") or connection.get("account_name"),
                    "followers": payload.get("followers_count") if payload.get("followers_count") is not None else payload.get("fan_count"),
                    "following": payload.get("follows_count"),
                    "media_count": payload.get("media_count"),
                    "profile_image_url": ((payload.get("picture") or {}).get("data") or {}).get("url") if platform == "facebook" else payload.get("profile_picture_url"),
                }
            except Exception as exc:
                logger.warning("Platform stats fetch failed for %s: %s", platform, type(exc).__name__)
                stats[platform] = {"status": "unavailable"}
    return {"stats": stats, "read_only": True}


@app.get("/api/v1/youtube/channel", tags=["youtube"])
async def get_youtube_channel(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Return read-only YouTube channel identity and statistics."""
    user, supabase = context
    try:
        result = await run_in_threadpool(
            lambda: supabase.table("platform_connections")
            .select("id,external_account_id,account_name,access_token_ciphertext,refresh_token_ciphertext,token_expires_at")
            .eq("owner_user_id", user.id)
            .eq("platform", "youtube")
            .eq("connection_status", "connected")
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        rows = getattr(result, "data", None) or []
        if not rows:
            raise HTTPException(status_code=404, detail="لا يوجد اتصال YouTube محفوظ لهذا المستخدم.")
        connection = rows[0]
        try:
            access_token = await ensure_fresh_youtube_access_token(
                supabase=supabase,
                vault=TokenVault(),
                connection=connection,
                owner_user_id=str(user.id),
            )
        except YouTubeTokenRefreshError as refresh_exc:
            logger.warning("YouTube token refresh failed: %s", refresh_exc.error_code)
            raise HTTPException(status_code=401, detail="انتهت صلاحية اتصال YouTube وتعذر تجديده. أعد ربط القناة.") from refresh_exc
        async with httpx.AsyncClient(timeout=20.0) as http:
            response = await http.get(
                "https://youtube.googleapis.com/youtube/v3/channels",
                params={"part": "snippet,statistics", "mine": "true", "maxResults": 50},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if response.status_code == 401:
            raise HTTPException(status_code=401, detail="انتهت صلاحية اتصال YouTube. أعد ربط القناة.")
        if response.status_code == 403:
            raise HTTPException(status_code=403, detail="لا تتوفر صلاحية قراءة إحصائيات القناة.")
        if response.status_code >= 400:
            raise HTTPException(status_code=502, detail="تعذر جلب بيانات القناة من YouTube.")
        payload = response.json()
        items = payload.get("items", []) if isinstance(payload, dict) else []
        if not items:
            raise HTTPException(status_code=404, detail="لم يعثر YouTube على قناة لهذا الحساب.")
        item = items[0]
        snippet = item.get("snippet") or {}
        stats = item.get("statistics") or {}
        return {"channel": {
            "id": str(item.get("id") or ""),
            "title": str(snippet.get("title") or connection.get("account_name") or ""),
            "thumbnail_url": ((snippet.get("thumbnails") or {}).get("high") or {}).get("url"),
            "profile_image_url": ((snippet.get("thumbnails") or {}).get("high") or {}).get("url"),
            "subscriber_count": stats.get("subscriberCount"),
            "video_count": stats.get("videoCount"),
            "view_count": stats.get("viewCount"),
            "hidden_subscriber_count": bool(stats.get("hiddenSubscriberCount", False)),
        }}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("YouTube channel lookup failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تحميل بيانات قناة YouTube حالياً.") from exc



async def _youtube_growth(supabase: Client, owner_user_id: str, connection: dict[str, Any] | None, days: int) -> dict[str, Any]:
    """YouTube's part of the growth report, or the reason it cannot be read."""
    if connection is None:
        return {"status": "not_connected"}
    scopes = connection.get("granted_scopes")
    missing = {
        "status": "needs_permission",
        "missing": [growth_analytics.YOUTUBE_ANALYTICS_SCOPE],
        "grant_via": growth_analytics.PERMISSION_SOURCE["youtube"],
    }
    if not isinstance(scopes, (list, tuple)) or growth_analytics.YOUTUBE_ANALYTICS_SCOPE not in scopes:
        return missing
    try:
        access_token = await ensure_fresh_youtube_access_token(
            supabase=supabase,
            vault=TokenVault(),
            connection=connection,
            owner_user_id=owner_user_id,
        )
    except YouTubeTokenRefreshError as exc:
        logger.warning("YouTube token refresh failed: %s", exc.error_code)
        return {"status": "reconnect_required"}
    try:
        async with httpx.AsyncClient(timeout=20.0) as http:
            report = await growth_analytics.fetch_youtube_growth(access_token, days=days, http=http)
    except growth_analytics.AnalyticsError as exc:
        logger.warning("YouTube growth report failed: %s [%s]", exc.code, ",".join(exc.reasons))
        if exc.code == "youtube_token_rejected":
            return {"status": "reconnect_required"}
        if exc.code == "youtube_analytics_forbidden":
            return missing
        if exc.code == "youtube_analytics_api_disabled":
            return {"status": "setup_required", "setup": "youtube_analytics_api"}
        return {"status": "unavailable", "error_code": exc.code}
    except httpx.HTTPError as exc:
        logger.warning("YouTube growth report failed: %s", type(exc).__name__)
        return {"status": "unavailable", "error_code": "youtube_unreachable"}
    return {"status": "ok", "account_name": str(connection.get("account_name") or ""), **report}


@app.get("/api/v1/analytics/growth", tags=["analytics"])
async def get_growth_analytics(
    days: int = 28,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Which content brought new followers, read live from the platforms; nothing is stored."""
    if days not in growth_analytics.ALLOWED_DAYS:
        raise HTTPException(status_code=422, detail="الفترة المتاحة 7 أيام أو 28 أو 90 يوماً.")
    user, supabase = context
    try:
        result = await run_in_threadpool(
            lambda: supabase.table("platform_connections")
            .select(
                "id,platform,external_account_id,account_name,access_token_ciphertext,"
                "refresh_token_ciphertext,token_expires_at,granted_scopes"
            )
            .eq("owner_user_id", user.id)
            .eq("connection_status", "connected")
            .order("created_at", desc=True)
            .execute()
        )
    except Exception as exc:
        logger.error("Growth analytics connection lookup failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تحميل التحليلات حالياً.") from exc
    latest: dict[str, dict[str, Any]] = {}
    for row in getattr(result, "data", None) or []:
        if isinstance(row, dict):
            latest.setdefault(str(row.get("platform")), row)
    return {
        "days": days,
        "platforms": {
            "youtube": await _youtube_growth(supabase, str(user.id), latest.get("youtube"), days),
            "facebook": growth_analytics.meta_platform_status("facebook", latest.get("facebook")),
            "instagram": growth_analytics.meta_platform_status("instagram", latest.get("instagram")),
        },
    }


@app.get("/api/v1/content", tags=["content"])
async def list_platform_content(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Aggregate real, read-only recent content from connected YouTube, Facebook and Instagram accounts."""
    user, supabase = context
    try:
        result = await run_in_threadpool(
            lambda: supabase.table("platform_connections")
            .select(
                "id,platform,external_account_id,account_name,access_token_ciphertext,"
                "refresh_token_ciphertext,token_expires_at,connection_status"
            )
            .eq("owner_user_id", user.id)
            .eq("connection_status", "connected")
            .in_("platform", ["youtube", "facebook", "instagram"])
            .order("created_at", desc=True)
            .execute()
        )
        connections = getattr(result, "data", None) or []
    except Exception as exc:
        logger.error("Content connection lookup failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Unable to load connected content sources.") from exc

    vault = TokenVault()
    graph_version = configured_graph_version()
    items: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=20.0) as http:
        for connection in connections:
            platform = str(connection.get("platform") or "")
            account_id = str(connection.get("external_account_id") or "")
            account_name = str(connection.get("account_name") or account_id)
            source = {"platform": platform, "account_id": account_id, "account_name": account_name}
            try:
                if platform == "youtube":
                    # Renew an expiring access token exactly as the channel and publish paths do.
                    try:
                        token = await ensure_fresh_youtube_access_token(
                            supabase=supabase,
                            vault=vault,
                            connection=connection,
                            owner_user_id=str(user.id),
                            client=http,
                        )
                    except YouTubeTokenRefreshError as refresh_exc:
                        logger.warning("YouTube content token refresh failed: %s", refresh_exc.error_code)
                        sources.append({**source, "status": "reauthorization_required"})
                        continue
                    # Use the channel's uploads playlist; this requires only youtube.readonly.
                    channel_response = await http.get(
                        "https://youtube.googleapis.com/youtube/v3/channels",
                        params={"part": "contentDetails", "id": account_id, "maxResults": 1},
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    if channel_response.status_code >= 400:
                        state = "reauthorization_required" if channel_response.status_code == 401 else (
                            "permission_missing" if channel_response.status_code == 403 else "provider_error"
                        )
                        sources.append({**source, "status": state})
                        continue
                    channel_rows = (channel_response.json() or {}).get("items", [])
                    uploads_id = (((channel_rows[0] if channel_rows else {}).get("contentDetails") or {})
                                  .get("relatedPlaylists") or {}).get("uploads")
                    if not uploads_id:
                        sources.append({**source, "status": "unavailable", "reason": "uploads_playlist_unavailable"})
                        continue
                    response = await http.get(
                        "https://youtube.googleapis.com/youtube/v3/playlistItems",
                        params={"part": "snippet,contentDetails", "playlistId": uploads_id, "maxResults": 100},
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    if response.status_code >= 400:
                        state = "reauthorization_required" if response.status_code == 401 else (
                            "permission_missing" if response.status_code == 403 else "provider_error"
                        )
                        sources.append({**source, "status": state})
                        continue
                    rows = (response.json() or {}).get("items", [])
                    yt_stats: dict[str, dict[str, Any]] = {}
                    video_ids = [
                        str(((entry.get("snippet") or {}).get("resourceId") or {}).get("videoId")
                            or (entry.get("contentDetails") or {}).get("videoId") or "")
                        for entry in (rows if isinstance(rows, list) else [])
                    ]
                    video_ids = [vid for vid in video_ids if vid]
                    for start in range(0, len(video_ids), 50):
                        chunk = video_ids[start:start + 50]
                        stats_resp = await http.get(
                            "https://youtube.googleapis.com/youtube/v3/videos",
                            params={"part": "statistics", "id": ",".join(chunk)},
                            headers={"Authorization": f"Bearer {token}"},
                        )
                        if stats_resp.status_code < 400:
                            for v_item in (stats_resp.json() or {}).get("items", []):
                                vid = str(v_item.get("id") or "")
                                if vid:
                                    yt_stats[vid] = v_item.get("statistics") or {}
                    count = 0
                    for entry in rows if isinstance(rows, list) else []:
                        snippet = entry.get("snippet") or {}
                        details = entry.get("contentDetails") or {}
                        resource = snippet.get("resourceId") or {}
                        video_id = str(resource.get("videoId") or details.get("videoId") or "")
                        if not video_id:
                            continue
                        st = yt_stats.get(video_id) or {}
                        items.append({
                            "id": video_id, "platform": "youtube", "account_id": account_id,
                            "account_name": account_name, "text": strip_legacy_credits(snippet.get("title")),
                            "description": strip_legacy_credits(snippet.get("description")),
                            "created_at": details.get("videoPublishedAt") or snippet.get("publishedAt"),
                            "permalink": f"https://www.youtube.com/watch?v={video_id}",
                            "media_type": "video",
                            "media_url": ((snippet.get("thumbnails") or {}).get("high") or
                                          (snippet.get("thumbnails") or {}).get("medium") or {}).get("url"),
                            "view_count": int(st["viewCount"]) if str(st.get("viewCount", "")).isdigit() else None,
                            "like_count": int(st["likeCount"]) if str(st.get("likeCount", "")).isdigit() else None,
                            "comments_count": int(st["commentCount"]) if str(st.get("commentCount", "")).isdigit() else None,
                        })
                        count += 1
                    sources.append({**source, "status": "available", "items_returned": count})
                    continue

                if platform not in {"facebook", "instagram"}:
                    continue
                if not _is_approved_meta_account(str(platform), account_id):
                    continue
                token = vault.decrypt(str(connection.get("access_token_ciphertext") or ""))
                if not graph_version:
                    sources.append({**source, "status": "unavailable", "reason": "meta_graph_version_not_configured"})
                    continue
                if platform == "facebook":
                    response = await http.get(
                        f"https://graph.facebook.com/{graph_version}/{account_id}/posts",
                        params={"fields": "id,message,created_time,permalink_url,attachments{media,type,url,target},reactions.summary(true).limit(0),comments.summary(true).limit(0),shares", "limit": 100},
                        headers={"Authorization": f"Bearer {token}"},
                    )
                else:
                    response = await http.get(
                        f"https://graph.facebook.com/{graph_version}/{account_id}/media",
                        params={"fields": "id,caption,media_type,media_url,permalink,timestamp,thumbnail_url,like_count,comments_count", "limit": 25},
                        headers={"Authorization": f"Bearer {token}"},
                    )

                if response.status_code >= 400:
                    try:
                        error_data = response.json().get("error", {})
                    except ValueError:
                        error_data = {}
                    error_code = error_data.get("code") if isinstance(error_data, dict) else None
                    state = "reauthorization_required" if response.status_code == 401 or error_code == 190 else (
                        "permission_missing" if response.status_code == 403 or error_code in (10, 200) else "provider_error"
                    )
                    sources.append({**source, "status": state})
                    continue

                payload = response.json()
                rows = payload.get("data", []) if isinstance(payload, dict) else []
                count = 0
                for entry in rows if isinstance(rows, list) else []:
                    if not isinstance(entry, dict) or not entry.get("id"):
                        continue
                    attachments = (entry.get("attachments") or {}).get("data") or []
                    attachment = attachments[0] if attachments else {}
                    media_obj = attachment.get("media") or {}
                    media_url = entry.get("media_url") or entry.get("thumbnail_url") or media_obj.get("source") or media_obj.get("image", {}).get("src")
                    norm_metrics = normalize_post_metrics(platform, entry)
                    items.append({
                        "id": str(entry["id"]), "platform": platform, "account_id": account_id,
                        "account_name": account_name,
                        "text": strip_legacy_credits(entry.get("message") if platform == "facebook" else entry.get("caption")),
                        "created_at": entry.get("created_time") if platform == "facebook" else entry.get("timestamp"),
                        "permalink": entry.get("permalink_url") if platform == "facebook" else entry.get("permalink"),
                        "media_type": entry.get("media_type") if platform == "instagram" else (attachment.get("media_type") or attachment.get("type")),
                        "media_url": media_url,
                        "media_embed_url": (attachment.get("target") or {}).get("url") or attachment.get("url") or entry.get("permalink_url"),
                        "view_count": norm_metrics["view_count"],
                        "like_count": norm_metrics["like_count"],
                        "comments_count": norm_metrics["comments_count"],
                        "shares_count": norm_metrics["shares_count"],
                    })
                    count += 1
                sources.append({**source, "status": "available", "items_returned": count})
            except Exception as exc:
                logger.warning("Content fetch failed for %s account %s: %s", platform, account_id, type(exc).__name__)
                sources.append({**source, "status": "unavailable"})

    items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {"items": items, "count": len(items), "sources": sources, "read_only": True}



def _load_studio_connections_blocking(supabase: Client, owner_user_id: str) -> list[dict[str, Any]]:
    """Read only safe connection metadata for studio readiness; never select token fields."""
    result = (
        supabase.table("platform_connections")
        .select("platform,external_account_id,account_name,connection_status,granted_scopes,token_expires_at,created_at")
        .eq("owner_user_id", owner_user_id)
        .in_("platform", ["youtube", "facebook", "instagram"])
        .order("created_at", desc=True)
        .execute()
    )
    rows = getattr(result, "data", None) or []
    return [row for row in rows if isinstance(row, dict)]


async def _load_studio_connections(supabase: Client, owner_user_id: str) -> list[dict[str, Any]]:
    """Run the blocking Supabase lookup off the event loop."""
    return await run_in_threadpool(_load_studio_connections_blocking, supabase, owner_user_id)


async def _validate_studio_media_asset(
    supabase: Client, owner_user_id: str, payload: StudioPostPayload, *, apply_measured: bool = False
) -> None:
    """Ensure a referenced media asset is ready and belongs to this authenticated owner.

    With ``apply_measured`` (payloads that arrive from the browser), the file's type,
    size and measured duration and proportions replace whatever the browser sent.
    Stored drafts are never rewritten here: their fingerprint is already recorded.
    """
    if payload.media.asset_id is None:
        return
    result = (
        supabase.table("studio_media_assets")
        .select("id,media_type,mime_type,size_bytes,metadata" if apply_measured else "id")
        .eq("id", str(payload.media.asset_id))
        .eq("owner_user_id", owner_user_id)
        .eq("status", "ready")
        .limit(1)
        .execute()
    )
    rows = getattr(result, "data", None) or []
    if not rows:
        raise HTTPException(status_code=422, detail="ملف الوسائط المحدد غير موجود أو لم يكتمل رفعه.")
    if apply_measured:
        _apply_measured_media(payload, rows[0])


def _apply_measured_media(payload: StudioPostPayload, asset: dict[str, Any]) -> None:
    """Copy the stored file's facts into the payload, rounded as the editor shows them."""
    media = payload.media
    if asset.get("media_type") in ("image", "video") and media.media_type.value != "carousel":
        media.media_type = type(media.media_type)(asset["media_type"])
    if isinstance(asset.get("mime_type"), str):
        media.mime_type = asset["mime_type"]
    if isinstance(asset.get("size_bytes"), int) and asset["size_bytes"] > 0:
        media.size_mb = round(asset["size_bytes"] / 1048576, 2)
    measured = public_properties(asset.get("metadata"))
    if measured["aspect_ratio"]:
        media.aspect_ratio = measured["aspect_ratio"]
        media.duration_sec = measured["duration_sec"] if asset.get("media_type") == "video" else None

@app.get("/api/v1/studio/capabilities", tags=["studio"])
async def studio_capabilities(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Return platform limits and owner-scoped connection readiness without secrets."""
    user, supabase = context
    try:
        connections = await _load_studio_connections(supabase, str(user.id))
        return build_platform_capabilities(connections)
    except Exception as exc:
        logger.error("Studio capabilities lookup failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Unable to load studio capabilities.") from exc


@app.post("/api/v1/studio/preflight", tags=["studio"])
async def studio_preflight(
    payload: StudioPostPayload,
    request: Request,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Validate content and actual owner-scoped scopes; never writes or publishes."""
    user, supabase = context
    try:
        await _validate_studio_media_asset(supabase, str(user.id), payload, apply_measured=True)
        connections = await _load_studio_connections(supabase, str(user.id))
        report = evaluate_studio_preflight(payload, connections)
        report.payload_fingerprint = canonical_payload_fingerprint(
            payload, request.headers.get("X-Studio-Asset-Url")
        )
        return report.model_dump(mode="json")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio preflight failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Unable to complete studio preflight.") from exc


@app.post("/api/v1/studio/dry-run", tags=["studio"])
async def studio_dry_run(
    payload: StudioPostPayload,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Run an isolated, deterministic simulation; no platform calls or database writes."""
    user, supabase = context
    try:
        await _validate_studio_media_asset(supabase, str(user.id), payload, apply_measured=True)
        connections = await _load_studio_connections(supabase, str(user.id))
        return build_studio_simulation(payload, connections).model_dump(mode="json")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio dry-run simulation failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Unable to complete studio simulation.") from exc


@app.get("/api/v1/studio/drafts", tags=["studio-drafts"])
def list_studio_drafts(
    response: Response,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """List only the authenticated owner's durable, non-archived drafts."""
    user, supabase = context
    response.headers["Cache-Control"] = "private, no-store"
    try:
        items = SupabaseStudioRepository(supabase).list_drafts(str(user.id))
        return {"items": items, "persistence_mode": "supabase"}
    except Exception as exc:
        logger.error("Studio draft list failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062a\u062d\u0645\u064a\u0644 \u0627\u0644\u0645\u0633\u0648\u062f\u0627\u062a \u0627\u0644\u0645\u062d\u0641\u0648\u0638\u0629.") from exc


@app.post("/api/v1/studio/drafts", tags=["studio-drafts"])
async def save_studio_draft(
    body: StudioDraftUpsert,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Persist an owner-scoped draft through the audited database RPC."""
    user, supabase = context
    try:
        await _validate_studio_media_asset(supabase, str(user.id), body.payload, apply_measured=True)
        saved = SupabaseStudioRepository(supabase).save_draft(
            str(user.id),
            body.model_dump(mode="json"),
        )
        return {"draft": saved, "persistence_mode": "supabase"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio draft save failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062d\u0641\u0638 \u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u0641\u064a \u0642\u0627\u0639\u062f\u0629 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a.") from exc


@app.delete("/api/v1/studio/drafts/{draft_id}", tags=["studio-drafts"])
async def archive_studio_draft(
    draft_id: str,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Archive a draft without physically deleting its audit or media references."""
    user, supabase = context
    try:
        archived = SupabaseStudioRepository(supabase).archive_draft(str(user.id), draft_id)
        if not archived:
            raise HTTPException(status_code=404, detail="\u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u063a\u064a\u0631 \u0645\u0648\u062c\u0648\u062f\u0629 \u0623\u0648 \u0645\u0624\u0631\u0634\u0641\u0629 \u0645\u0633\u0628\u0642\u0627\u064b.")
        return {"id": draft_id, "status": "archived"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio draft archive failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u0623\u0631\u0634\u0641\u0629 \u0627\u0644\u0645\u0633\u0648\u062f\u0629.") from exc


@app.get("/api/v1/studio/approvals", tags=["studio-workflow"])
def list_studio_approvals(
    response: Response,
    draft_id: str | None = None,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """List the owner's durable approval state and history."""
    user, supabase = context
    response.headers["Cache-Control"] = "private, no-store"
    try:
        items = SupabaseStudioRepository(supabase).list_approvals(str(user.id), draft_id)
        return {"items": items}
    except Exception as exc:
        logger.error("Studio approval list failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062a\u062d\u0645\u064a\u0644 \u0633\u062c\u0644 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0627\u062a.") from exc


@app.post("/api/v1/studio/drafts/{draft_id}/approval", tags=["studio-workflow"])
async def request_studio_approval(
    draft_id: str,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Re-run server-side preflight and create an approval for the exact saved revision."""
    user, supabase = context
    owner_id = str(user.id)
    try:
        result = (
            supabase.table("studio_drafts")
            .select("id,payload,asset_url,media_asset_id,payload_fingerprint,status")
            .eq("id", draft_id)
            .eq("owner_user_id", owner_id)
            .eq("status", "draft")
            .limit(1)
            .execute()
        )
        rows = getattr(result, "data", None) or []
        if len(rows) != 1:
            raise HTTPException(status_code=404, detail="\u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u063a\u064a\u0631 \u0645\u0648\u062c\u0648\u062f\u0629 \u0623\u0648 \u0645\u0624\u0631\u0634\u0641\u0629.")
        draft = rows[0]
        payload = StudioPostPayload.model_validate(draft["payload"])
        if payload.scheduled_for is None:
            raise HTTPException(status_code=422, detail="\u062d\u062f\u062f \u0645\u0648\u0639\u062f\u0627\u064b \u0645\u0633\u062a\u0642\u0628\u0644\u064a\u0627\u064b \u0642\u0628\u0644 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629.")
        await _validate_studio_media_asset(supabase, owner_id, payload)
        connections = await _load_studio_connections(supabase, owner_id)
        report = evaluate_studio_preflight(payload, connections)
        if report.overall_status != "ready_for_dry_run":
            raise HTTPException(
                status_code=422,
                detail={"message": "\u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u063a\u064a\u0631 \u062c\u0627\u0647\u0632\u0629 \u0644\u0644\u0645\u0648\u0627\u0641\u0642\u0629.", "preflight": report.model_dump(mode="json")},
            )
        report.persistence_mode = "supabase"
        report.payload_fingerprint = canonical_payload_fingerprint(payload, draft.get("asset_url"))
        checked_at = datetime.now(timezone.utc)
        repository = SupabaseStudioRepository(supabase)
        approval = repository.create_approval(
            owner_id, draft_id, payload, report, checked_at, draft.get("asset_url")
        )
        if approval.get("status") == "pending":
            targets = {item.value for item in payload.target_platforms}
            publish_targets = {
                "facebook": "facebook_news_publish",
                "instagram": "instagram_reels_publish",
            }
            schedules = repository.list_schedules(owner_id)
            selected_schedules = [
                next(
                    (
                        row for row in schedules
                        if row.get("owner_user_id") == owner_id
                        and row.get("target_key") == publish_targets.get(platform)
                    ),
                    None,
                )
                for platform in sorted(targets)
            ]
            auto_modes = {
                row.get("execution_mode")
                for row in selected_schedules
                if isinstance(row, dict)
            }
            can_auto_approve = (
                targets
                and targets.issubset({"facebook", "instagram"})
                and len(selected_schedules) == len(targets)
                and all(
                    isinstance(row, dict)
                    and row.get("enabled") is True
                    and row.get("approval_mode") == "auto"
                    and row.get("require_approval") is True
                    for row in selected_schedules
                )
                and len(auto_modes) == 1
                and next(iter(auto_modes), None) in {"dry_run", "live"}
            )
            if can_auto_approve:
                automatic = repository.auto_approve_studio_approval(owner_id, str(approval["id"]))
                if automatic.get("status") == "approved":
                    approval = automatic
        return {"approval": approval, "preflight": report.model_dump(mode="json")}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio approval request failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u0625\u0646\u0634\u0627\u0621 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629.") from exc


@app.post("/api/v1/studio/approvals/{approval_id}/decision", tags=["studio-workflow"])
async def decide_studio_approval(
    approval_id: str,
    body: StudioApprovalDecision,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Approve only a current, recently preflighted revision; rejection remains available."""
    user, supabase = context
    owner_id = str(user.id)
    try:
        repository = SupabaseStudioRepository(supabase)
        approval = repository.get_approval(owner_id, approval_id)
        if approval is None:
            raise HTTPException(status_code=404, detail="\u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u063a\u064a\u0631 \u0645\u0648\u062c\u0648\u062f.")
        checked_at: datetime | None = None
        if body.decision == "approved":
            result = (
                supabase.table("studio_drafts")
                .select("id,payload,asset_url,status")
                .eq("id", approval["draft_id"])
                .eq("owner_user_id", owner_id)
                .eq("status", "draft")
                .limit(1)
                .execute()
            )
            rows = getattr(result, "data", None) or []
            if len(rows) != 1:
                raise HTTPException(status_code=409, detail="\u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u0644\u0645 \u062a\u0639\u062f \u0645\u062a\u0627\u062d\u0629\u061b \u0623\u0639\u062f \u062d\u0641\u0638\u0647\u0627.")
            draft = rows[0]
            payload = StudioPostPayload.model_validate(draft["payload"])
            await _validate_studio_media_asset(supabase, owner_id, payload)
            connections = await _load_studio_connections(supabase, owner_id)
            report = evaluate_studio_preflight(payload, connections)
            if report.overall_status != "ready_for_dry_run":
                raise HTTPException(
                    status_code=422,
                    detail={"message": "\u0641\u0634\u0644 \u0641\u062d\u0635 \u0627\u0644\u062c\u0627\u0647\u0632\u064a\u0629 \u0627\u0644\u0623\u062e\u064a\u0631.", "preflight": report.model_dump(mode="json")},
                )
            checked_at = datetime.now(timezone.utc)
        result = repository.decide_approval(
            owner_id, approval_id, body.decision, checked_at, body.decision_note
        )
        if result.get("status") == "superseded":
            raise HTTPException(status_code=409, detail="تغيّرت المسودة أو حالة الطلب؛ أعد تحميل الصفحة قبل الموافقة.")
        return {"approval": result}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio approval decision failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062a\u0633\u062c\u064a\u0644 \u0642\u0631\u0627\u0631 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629.") from exc



@app.post("/api/v1/studio/approvals/{approval_id}/dry-run", tags=["studio-workflow"])
async def complete_studio_approval_dry_run(
    approval_id: str,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Run the approved saved revision in simulation only and persist completion."""
    user, supabase = context
    owner_id = str(user.id)
    try:
        repository = SupabaseStudioRepository(supabase)
        approval = repository.get_approval(owner_id, approval_id)
        if approval is None:
            raise HTTPException(status_code=404, detail="\u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u063a\u064a\u0631 \u0645\u0648\u062c\u0648\u062f.")
        if approval["status"] == "dry_run_completed":
            return {"approval": approval, "already_completed": True}
        if approval["status"] != "approved":
            raise HTTPException(status_code=409, detail="\u064a\u062c\u0628 \u0627\u0639\u062a\u0645\u0627\u062f \u0627\u0644\u0637\u0644\u0628 \u0642\u0628\u0644 \u062a\u0634\u063a\u064a\u0644 \u0627\u0644\u0641\u062d\u0635 \u0627\u0644\u062a\u062c\u0631\u064a\u0628\u064a.")
        result = (
            supabase.table("studio_drafts")
            .select("id,payload,asset_url,payload_fingerprint,status")
            .eq("id", approval["draft_id"])
            .eq("owner_user_id", owner_id)
            .eq("status", "draft")
            .limit(1)
            .execute()
        )
        rows = getattr(result, "data", None) or []
        if len(rows) != 1:
            raise HTTPException(status_code=409, detail="\u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u0644\u0645 \u062a\u0639\u062f \u0645\u062a\u0627\u062d\u0629.")
        draft = rows[0]
        if draft.get("payload_fingerprint") != approval.get("payload_fingerprint"):
            repository.complete_dry_run(owner_id, approval_id, "stale-revision")
            raise HTTPException(status_code=409, detail="تغيّرت المسودة بعد اعتمادها؛ أعد إرسال طلب موافقة جديد.")
        payload = StudioPostPayload.model_validate(draft["payload"])
        await _validate_studio_media_asset(supabase, owner_id, payload)
        connections = await _load_studio_connections(supabase, owner_id)
        preflight = evaluate_studio_preflight(payload, connections)
        if preflight.overall_status != "ready_for_dry_run":
            raise HTTPException(
                status_code=422,
                detail={"message": "\u0641\u0634\u0644 \u0641\u062d\u0635 \u0627\u0644\u062c\u0627\u0647\u0632\u064a\u0629 \u0642\u0628\u0644 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629.", "preflight": preflight.model_dump(mode="json")},
            )
        simulation = build_studio_simulation(payload, connections).model_dump(mode="json")
        simulation_id = hashlib.sha256(
            f"{approval_id}|{approval['payload_fingerprint']}|{datetime.now(timezone.utc).isoformat()}".encode("utf-8")
        ).hexdigest()[:32]
        completed = repository.complete_dry_run(owner_id, approval_id, simulation_id)
        if completed.get("status") != "dry_run_completed":
            raise HTTPException(status_code=409, detail="تغيّرت المسودة أثناء المحاكاة؛ أعد المحاولة بعد تحديث الصفحة.")
        return {"approval": completed, "preflight": preflight.model_dump(mode="json"), "simulation": simulation}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio approval dry-run failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u0625\u0643\u0645\u0627\u0644 \u0627\u0644\u0641\u062d\u0635 \u0627\u0644\u062a\u062c\u0631\u064a\u0628\u064a.") from exc


def _decorate_studio_schedules(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    decorated = []
    for source in items:
        item = dict(source)
        if item.get("enabled") and item.get("schedule_slots"):
            try:
                next_run = _compute_next_run_safe(
                    item["schedule_slots"], item.get("timezone") or "Asia/Amman", now
                )
                item["next_run_at"] = next_run.isoformat() if next_run else None
                if item.get("last_error_code") == "schedule_time_invalid":
                    item["last_error_code"] = None
            except Exception as exc:
                logger.warning("Unable to compute next studio schedule run: %s", type(exc).__name__)
                item["next_run_at"] = None
                item["last_error_code"] = "schedule_time_invalid"
        else:
            item["next_run_at"] = None
        decorated.append(item)
    return decorated


@app.get("/api/v1/studio/workflow-state", tags=["studio-workflow"])
def get_studio_workflow_state(
    response: Response,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Return the owner's approvals, audit events, schedules and jobs in one request."""
    user, supabase = context
    owner_id = str(user.id)
    response.headers["Cache-Control"] = "private, no-store"
    try:
        supabase.rpc(
            "reconcile_stale_studio_publish_jobs",
            {"p_owner_user_id": owner_id},
        ).execute()
        repository = SupabaseStudioRepository(supabase)
        # Four independent owner-scoped reads; run them side by side (after the
        # reconciliation above) so the response costs one database round trip, not four.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="workflow-state") as pool:
            approvals = pool.submit(repository.list_approvals, owner_id)
            events = pool.submit(repository.list_events, owner_id, 200)
            schedules = pool.submit(repository.list_schedules, owner_id)
            publish_jobs = pool.submit(repository.list_publish_jobs, owner_id, 200)
            return {
                "approvals": approvals.result(),
                "events": events.result(),
                "schedules": _decorate_studio_schedules(schedules.result()),
                "publish_jobs": publish_jobs.result(),
                "persistence_mode": "supabase",
                "execution_mode": "dry_run",
            }
    except Exception as exc:
        logger.error("Studio workflow state failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062a\u062d\u0645\u064a\u0644 \u062d\u0627\u0644\u0629 \u0633\u064a\u0631 \u0627\u0644\u0639\u0645\u0644.") from exc


@app.get("/api/v1/studio/workflow-events", tags=["studio-workflow"])
def list_studio_workflow_events(
    response: Response,
    limit: int = 100,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Read the append-only owner-scoped workflow audit trail."""
    user, supabase = context
    response.headers["Cache-Control"] = "private, no-store"
    try:
        items = SupabaseStudioRepository(supabase).list_events(str(user.id), limit)
        return {"items": items}
    except Exception as exc:
        logger.error("Studio workflow event list failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062a\u062d\u0645\u064a\u0644 \u0633\u062c\u0644 \u0627\u0644\u0639\u0645\u0644\u064a\u0627\u062a.") from exc


@app.get("/api/v1/studio/automation-schedules", tags=["studio-automation"])
def list_studio_automation_schedules(
    response: Response,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """List the owner's disabled-by-default automation schedules."""
    user, supabase = context
    response.headers["Cache-Control"] = "private, no-store"
    try:
        items = _decorate_studio_schedules(SupabaseStudioRepository(supabase).list_schedules(str(user.id)))
        return {"items": items}
    except Exception as exc:
        logger.error("Studio automation schedule list failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062a\u062d\u0645\u064a\u0644 \u062c\u062f\u0627\u0648\u0644 \u0627\u0644\u062a\u0634\u063a\u064a\u0644.") from exc


@app.put("/api/v1/studio/automation-schedules/{target_key}", tags=["studio-automation"])
async def save_studio_automation_schedule(
    target_key: str,
    body: StudioAutomationScheduleUpdate,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Persist an owner-scoped DB gate for up to five custom Asia/Amman times."""
    user, supabase = context
    if target_key not in {"facebook_news_generate", "facebook_news_publish", "instagram_reels_generate", "instagram_reels_publish"}:
        raise HTTPException(status_code=404, detail="\u0647\u062f\u0641 \u0627\u0644\u062c\u062f\u0648\u0644\u0629 \u063a\u064a\u0631 \u0645\u062f\u0639\u0648\u0645.")
    publish_targets = {"facebook_news_publish", "instagram_reels_publish"}
    if body.execution_mode == "live" and target_key not in publish_targets:
        raise HTTPException(status_code=422, detail="LIVE is supported only for Facebook/Instagram publish targets.")
    if body.approval_mode == "auto" and target_key not in publish_targets:
        raise HTTPException(status_code=422, detail="Automatic approval is supported only for publish targets.")
    if body.require_approval is not True:
        raise HTTPException(status_code=422, detail="A recorded approval is required in both manual and automatic approval modes.")
    try:
        slots = _normalize_custom_schedule_slots(
            [slot.model_dump(mode="json") for slot in body.schedule_slots]
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        now = datetime.now(timezone.utc)
        ensure_no_seasonal_offset(body.timezone, now.year)
        next_run = (
            _compute_next_run_safe(slots, body.timezone, now)
            if body.enabled else None
        )
        saved = SupabaseStudioRepository(supabase).save_schedule(
            {
                "p_owner_user_id": str(user.id),
                "p_target_key": target_key,
                "p_enabled": body.enabled,
                "p_execution_mode": body.execution_mode,
                "p_approval_mode": body.approval_mode,
                "p_require_approval": body.require_approval,
                "p_timezone": body.timezone,
                "p_schedule_slots": slots,
                "p_next_run_at": next_run.isoformat() if next_run else None,
            }
        )
        return {
            "schedule": saved,
            "timezone": body.timezone,
            "execution_mode": body.execution_mode,
            "approval_mode": body.approval_mode,
        }
    except ScheduleTimezoneError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Studio automation schedule save failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062d\u0641\u0638 \u062c\u062f\u0648\u0644 \u0627\u0644\u062a\u0634\u063a\u064a\u0644.") from exc


@app.post("/api/v1/studio/automation-schedules/emergency-stop", tags=["studio-automation"])
async def emergency_stop_studio_schedules(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Owner-only kill switch: immediately disable all active automation schedules."""
    user, supabase = context
    try:
        return pause_all_schedules(
            SupabaseStudioRepository(supabase),
            str(user.id),
            reason="owner_api_emergency_stop",
        )
    except EmergencyStopError as exc:
        raise HTTPException(status_code=403, detail="غير مصرح بتنفيذ الإيقاف الطارئ.") from exc
    except Exception as exc:
        logger.error("Emergency stop failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تنفيذ الإيقاف الطارئ حالياً.") from exc


def _scheduler_repository() -> SupabaseStudioRepository:
    return SupabaseStudioRepository(get_supabase_client())


@app.post("/api/v1/internal/scheduler/tick", include_in_schema=False)
async def scheduler_tick_route(request: Request) -> JSONResponse:
    """Database wake-up for due publish slots; a tick id is accepted once, then run in the background."""
    not_accepted = HTTPException(status_code=403, detail="Not accepted.")
    if not scheduler_tick.allow_attempt():
        raise HTTPException(status_code=429, detail="Too many requests.")
    raw = await request.body()
    if len(raw) > scheduler_tick.MAX_BODY_BYTES:
        raise not_accepted
    try:
        tick_id = scheduler_tick.parse_tick_id(json.loads(raw))
    except ValueError:
        tick_id = None
    if tick_id is None:
        raise not_accepted
    repository = _scheduler_repository()
    try:
        accepted = await run_in_threadpool(repository.consume_scheduler_tick, tick_id)
    except Exception as exc:
        logger.error("Scheduler tick could not be checked: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Scheduler is unavailable.") from exc
    if not accepted:
        raise not_accepted
    if not scheduler_tick.try_begin_run():
        try:
            await run_in_threadpool(repository.finish_scheduler_tick, tick_id, "busy", {})
        except Exception as exc:
            logger.error("Scheduler tick outcome was not recorded: %s", type(exc).__name__)
        return JSONResponse({"status": "busy"}, status_code=202)
    scheduler_tick.start_run_thread(repository, tick_id)
    return JSONResponse({"status": "accepted"}, status_code=202)


@app.post("/api/v1/studio/publish-now", tags=["studio-automation"])
async def studio_publish_now(
    payload: dict[str, Any],
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Owner-only live Publish Now across YouTube, Facebook, and Instagram."""
    user, supabase = context
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="بيانات الطلب غير صالحة.")
    # Optional per-platform copies from the editor; each falls back to ``caption``.
    platform_texts = {
        platform: value
        for platform, value in (
            ("youtube", payload.get("youtube_description")),
            ("facebook", payload.get("facebook_message")),
            ("instagram", payload.get("instagram_caption")),
        )
        if isinstance(value, str) and value.strip()
    }
    raw_tags = payload.get("youtube_tags")
    youtube_tags = [tag for tag in raw_tags if isinstance(tag, str)] if isinstance(raw_tags, list) else []
    raw_link = payload.get("facebook_link_url")
    try:
        return await execute_live_publish_now(
            supabase=supabase,
            owner_user_id=str(user.id),
            platforms=payload.get("platforms") or [],
            title=str(payload.get("title") or ""),
            caption=str(payload.get("caption") or ""),
            platform_texts=platform_texts,
            youtube_tags=youtube_tags,
            facebook_link_url=raw_link if isinstance(raw_link, str) and raw_link.strip() else None,
            media_asset_id=payload.get("media_asset_id") or None,
            facebook_post_type=str(payload.get("facebook_post_type") or "video"),
            instagram_post_type=str(payload.get("instagram_post_type") or "reel"),
            youtube_privacy_status=str(payload.get("youtube_privacy_status") or "private"),
            facebook_page_id=str(payload.get("facebook_page_id") or "").strip() or None,
            instagram_account_id=str(payload.get("instagram_account_id") or "").strip() or None,
            confirm_live=payload.get("confirm_live") is True,
            idempotency_key=str(payload.get("idempotency_key") or "") or None,
        )
    except LivePublishError as exc:
        # The machine-readable code lets the dashboard tell "already in flight" from a
        # validation failure without parsing the localized message.
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc),
            headers={"X-HT-Error-Code": exc.error_code},
        ) from exc
    except Exception as exc:
        logger.error("Live publish endpoint failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تنفيذ النشر الحي حالياً.") from exc


@app.get("/api/v1/studio/publish-jobs", tags=["studio-automation"])
def list_studio_publish_jobs(
    response: Response,
    limit: int = 100,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Read the owner's queue and reconcile expired live leases on demand only."""
    user, supabase = context
    owner_id = str(user.id)
    response.headers["Cache-Control"] = "private, no-store"
    try:
        supabase.rpc(
            "reconcile_stale_studio_publish_jobs",
            {"p_owner_user_id": owner_id},
        ).execute()
        items = SupabaseStudioRepository(supabase).list_publish_jobs(owner_id, limit)
        return {"items": items}
    except Exception as exc:
        logger.error("Studio publish job list failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="\u062a\u0639\u0630\u0631 \u062a\u062d\u0645\u064a\u0644 \u0642\u0627\u0626\u0645\u0629 \u0645\u0647\u0627\u0645 \u0627\u0644\u0646\u0634\u0631.") from exc



def _studio_media_asset_is_referenced(
    supabase: Client, asset_id: str, *, with_reason: bool = False
) -> bool | str | None:
    """Check only active references; optionally return the reason for an API conflict."""
    active_draft = (
        supabase.table("studio_drafts")
        .select("id")
        .eq("media_asset_id", asset_id)
        .eq("status", "draft")
        .is_("archived_at", "null")
        .limit(1)
        .execute()
    )
    if getattr(active_draft, "data", None):
        return "مرتبط بمسودة نشطة" if with_reason else True

    active_job = (
        supabase.table("studio_publish_jobs")
        .select("id")
        .eq("media_asset_id", asset_id)
        .in_("status", [
            "queued", "preparing", "publishing", "skipped_waiting_approval",
            "failed_retryable", "uncertain",
        ])
        .limit(1)
        .execute()
    )
    if getattr(active_job, "data", None):
        return "مرتبط بمهمة نشر/جدولة قيد التنفيذ أو الانتظار" if with_reason else True
    return None if with_reason else False


def _cleanup_stale_studio_media_assets(supabase: Client, owner_id: str, now_dt: datetime) -> None:
    """Best-effort owner-scoped cleanup with atomic claims for expired pending rows."""
    now = now_dt.isoformat()
    cleanup_windows = (
        ("upload_pending", "created_at", 2),
        ("failed", "updated_at", 24),
    )
    for stale_status, age_column, stale_age in cleanup_windows:
        try:
            stale = (
                supabase.table("studio_media_assets")
                .select("id,storage_path,status")
                .eq("owner_user_id", owner_id)
                .eq("status", stale_status)
                .lt(age_column, (now_dt - timedelta(hours=stale_age)).isoformat())
                .limit(100)
                .execute()
            )
            for stale_asset in (getattr(stale, "data", None) or []):
                # Claim expired pending rows before touching Storage. This closes
                # the TOCTOU race with complete(), which only transitions pending
                # rows to ready. A failed row cannot be promoted by complete().
                if stale_status == "upload_pending":
                    try:
                        claimed = (
                            supabase.table("studio_media_assets")
                            .update({"status": "failed", "updated_at": now})
                            .eq("id", stale_asset["id"])
                            .eq("owner_user_id", owner_id)
                            .eq("status", "upload_pending")
                            .select("id")
                            .execute()
                        )
                    except Exception as claim_exc:
                        logger.error("Stale media cleanup claim failed: %s", type(claim_exc).__name__)
                        continue
                    if len(getattr(claimed, "data", None) or []) != 1:
                        # A concurrent completion won the state transition; do
                        # not delete the object.
                        continue
                    delete_from_status = "failed"
                else:
                    delete_from_status = "failed"

                try:
                    if _studio_media_asset_is_referenced(supabase, str(stale_asset["id"])):
                        continue
                except Exception as reference_exc:
                    logger.error("Stale media reference check failed: %s", type(reference_exc).__name__)
                    continue

                try:
                    removed = supabase.storage.from_("studio-media").remove([stale_asset["storage_path"]])
                    remove_state = classify_storage_remove_result(removed, stale_asset["storage_path"])
                except Exception as cleanup_exc:
                    if is_storage_remove_not_found_exception(cleanup_exc):
                        remove_state = "not_found_idempotent"
                    else:
                        logger.error("Stale media object cleanup failed: %s", type(cleanup_exc).__name__)
                        continue
                if remove_state not in {"removed", "not_found_idempotent"}:
                    logger.error("Stale media object cleanup returned an unrecognized failure.")
                    continue
                try:
                    retired = (
                        supabase.table("studio_media_assets")
                        .update({"status": "deleted", "updated_at": now})
                        .eq("id", stale_asset["id"])
                        .eq("owner_user_id", owner_id)
                        .eq("status", delete_from_status)
                        .select("id")
                        .execute()
                    )
                    # Zero affected rows means another request changed the state;
                    # never overwrite that newer state.
                    if len(getattr(retired, "data", None) or []) > 1:
                        logger.error("Stale media cleanup updated an unexpected number of rows.")
                except Exception as state_exc:
                    # Keep the failed row. Its updated_at controls the 24-hour
                    # retry window, and a later remove() 404/empty response is safe.
                    logger.error("Stale media state cleanup failed: %s", type(state_exc).__name__)
        except Exception as cleanup_exc:
            logger.error("Stale media cleanup scan failed: %s", type(cleanup_exc).__name__)


@app.post("/api/v1/studio/media/upload-url", tags=["studio-media"])
async def create_studio_media_upload_url(
    payload: StudioMediaUploadRequest,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Create an owner-bound signed upload URL for one private media object."""
    user, supabase = context
    extension = {
        "image/jpeg": ".jpg", "image/png": ".png",
        "video/mp4": ".mp4", "video/quicktime": ".mov",
    }[payload.mime_type]
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    # Pending objects expire with their 2-hour signed upload window; failed
    # rows are retained for 24 hours for diagnostics. This opportunistic cleanup
    # is owner-scoped and does not replace a scheduled global janitor.
    _cleanup_stale_studio_media_assets(supabase, str(user.id), now_dt)
    try:
        recent = (
            supabase.table("studio_media_assets")
            .select("id", count="exact")
            .eq("owner_user_id", str(user.id))
            .gte("created_at", (now_dt - timedelta(hours=1)).isoformat())
            .execute()
        )
        if int(getattr(recent, "count", 0) or 0) >= 20:
            raise HTTPException(status_code=429, detail="تجاوزت الحد المؤقت لرفع الملفات. حاول لاحقاً.")
        pending = (
            supabase.table("studio_media_assets")
            .select("id", count="exact")
            .eq("owner_user_id", str(user.id))
            .eq("status", "upload_pending")
            .gte("created_at", (now_dt - timedelta(hours=2)).isoformat())
            .execute()
        )
        if int(getattr(pending, "count", 0) or 0) >= 5:
            raise HTTPException(status_code=429, detail="لديك ملفات قيد الرفع بالفعل. أكملها أو انتظر انتهاء صلاحيتها.")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio media upload throttling lookup failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر التحقق من حد الرفع حالياً.") from exc
    asset_id = str(uuid.uuid4())
    storage_path = f"{user.id}/{asset_id}{extension}"
    try:
        inserted = (
            supabase.table("studio_media_assets")
            .insert({
                "id": asset_id, "owner_user_id": str(user.id),
                "storage_path": storage_path, "original_filename": payload.filename,
                "media_type": payload.media_type, "mime_type": payload.mime_type,
                "size_bytes": payload.size_bytes, "status": "upload_pending",
                "created_at": now, "updated_at": now,
            })
            .select("id").execute()
        )
        if not (getattr(inserted, "data", None) or []):
            raise RuntimeError("Media asset row was not created.")
        signed = supabase.storage.from_("studio-media").create_signed_upload_url(storage_path)
        token = signed.get("token")
        if not token:
            raise RuntimeError("Storage did not return a signed upload token.")
        return {
            "asset_id": asset_id, "storage_path": storage_path,
            "upload_token": token,
            "signed_upload_url": signed.get("signed_url") or signed.get("signedUrl"),
            "expires_in": 7200, "max_size_bytes": 50 * 1024 * 1024,
        }
    except HTTPException:
        raise
    except Exception as exc:
        try:
            supabase.table("studio_media_assets").delete().eq("id", asset_id).eq("owner_user_id", str(user.id)).execute()
        except Exception:
            pass
        logger.error("Studio media upload URL creation failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تجهيز رفع الملف إلى مكتبة الوسائط.") from exc


@app.post("/api/v1/studio/media/{asset_id}/complete", tags=["studio-media"])
async def complete_studio_media_upload(
    asset_id: str,
    response: Response,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Verify object size and magic bytes before making the asset publishable."""
    user, supabase = context
    response.headers["Cache-Control"] = "private, no-store"
    try:
        lookup = (
            supabase.table("studio_media_assets")
            .select("id,storage_path,mime_type,size_bytes,media_type,status,metadata")
            .eq("id", asset_id).eq("owner_user_id", str(user.id)).limit(1).execute()
        )
        rows = getattr(lookup, "data", None) or []
        if len(rows) != 1:
            raise HTTPException(status_code=404, detail="ملف الوسائط غير موجود.")
        asset = rows[0]
        if asset.get("status") == "ready":
            preview = supabase.storage.from_("studio-media").create_signed_url(asset["storage_path"], 600)
            return {
                "asset_id": asset_id, "status": "ready",
                "preview_url": preview.get("signedURL") or preview.get("signedUrl"),
                **public_properties(asset.get("metadata")),
            }
        if asset.get("status") != "upload_pending":
            raise HTTPException(status_code=409, detail="حالة الملف لا تسمح بإكمال الرفع.")
        async def reject_uploaded_object(detail: str) -> None:
            # Transition only the still-pending row. A zero-row result is a race:
            # do not delete the object because another request may have made it ready.
            try:
                state_update = (
                    supabase.table("studio_media_assets")
                    .update({
                        "status": "failed", "updated_at": datetime.now(timezone.utc).isoformat(),
                    })
                    .eq("id", asset_id)
                    .eq("owner_user_id", str(user.id))
                    .eq("status", "upload_pending")
                    .select("id")
                    .execute()
                )
            except Exception as state_exc:
                # The database outcome is unknown. Follow the agreed fail-closed
                # cleanup attempt, but never report success if state persistence failed.
                try:
                    removed = supabase.storage.from_("studio-media").remove([asset["storage_path"]])
                    if classify_storage_remove_result(removed, asset["storage_path"]) not in {"removed", "not_found_idempotent"}:
                        logger.error("Rejected media cleanup returned an unrecognized failure.")
                except Exception as cleanup_exc:
                    if not is_storage_remove_not_found_exception(cleanup_exc):
                        logger.error("Rejected media cleanup failed: %s", type(cleanup_exc).__name__)
                logger.error("Rejected media state update failed: %s", type(state_exc).__name__)
                raise HTTPException(
                    status_code=503,
                    detail="تعذّر تثبيت حالة رفض الملف؛ لن يُعتمد الملف.",
                ) from state_exc

            affected = getattr(state_update, "data", None) or []
            if len(affected) == 0:
                raise HTTPException(
                    status_code=409,
                    detail="تغيرت حالة الملف أثناء التحقق؛ أعد تحميل قائمة الوسائط.",
                )
            if len(affected) != 1:
                raise HTTPException(status_code=503, detail="تعذر تثبيت حالة الملف بأمان.")

            try:
                removed = supabase.storage.from_("studio-media").remove([asset["storage_path"]])
                remove_state = classify_storage_remove_result(removed, asset["storage_path"])
            except Exception as cleanup_exc:
                remove_state = (
                    "not_found_idempotent"
                    if is_storage_remove_not_found_exception(cleanup_exc)
                    else "error"
                )
                if remove_state == "error":
                    logger.error("Rejected media cleanup failed: %s", type(cleanup_exc).__name__)
            if remove_state not in {"removed", "not_found_idempotent"}:
                logger.error("Rejected media object cleanup returned an unrecognized failure.")
            # The row is already failed, so a storage cleanup problem is not a
            # transient completion failure and must not invite retrying this asset.
            raise HTTPException(status_code=422, detail=detail)

        expected_media_type = "image" if str(asset.get("mime_type", "")).startswith("image/") else "video"
        if asset.get("media_type") != expected_media_type:
            await reject_uploaded_object("نوع الوسيط المسجل لا يتطابق مع نوع الملف.")

        signed = supabase.storage.from_("studio-media").create_signed_url(asset["storage_path"], 300)
        download_url = signed.get("signedURL") or signed.get("signedUrl")
        if not download_url:
            raise RuntimeError("Storage did not return a verification URL.")
        header = b""
        total_size = None
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as http:
            async with http.stream("GET", download_url, headers={"Range": "bytes=0-31"}) as response:
                if response.status_code != 206:
                    await reject_uploaded_object("تعذّر قراءة جزء آمن من الملف المرفوع للتحقق منه.")
                content_range = response.headers.get("content-range", "")
                # A 206 Content-Length is only the returned range length, not the full object size.
                # Require the total from Content-Range; never infer it from Content-Length.
                import re
                match = re.fullmatch(r"bytes\s+0-31/(\d+)", content_range.strip(), flags=re.IGNORECASE)
                if match:
                    total_size = int(match.group(1))
                async for chunk in response.aiter_bytes():
                    header += chunk[:max(0, 32 - len(header))]
                    if len(header) >= 32:
                        break
        if total_size != int(asset["size_bytes"]):
            await reject_uploaded_object("حجم الملف الفعلي لا يطابق الحجم المعلن.")
        if not has_valid_media_signature(str(asset["mime_type"]), header):
            await reject_uploaded_object("محتوى الملف لا يطابق نوع الصورة أو الفيديو المعلن.")

        # The file is genuine: measure it here so the editor never has to ask for its
        # duration or proportions. A file that cannot be measured is still accepted.
        metadata = dict(asset.get("metadata") or {})
        try:
            metadata["properties"] = await probe_signed_url(
                download_url, str(asset["mime_type"]), int(asset["size_bytes"])
            )
        except MediaProbeError as probe_exc:
            logger.warning("Studio media could not be measured: %s", probe_exc.code)
        except Exception as probe_exc:  # measuring must never fail a verified upload
            logger.warning("Studio media measurement failed: %s", type(probe_exc).__name__)
        updated = (
            supabase.table("studio_media_assets")
            .update({"status": "ready", "metadata": metadata, "updated_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", asset_id).eq("owner_user_id", str(user.id))
            .eq("status", "upload_pending").select("id").execute()
        )
        if not (getattr(updated, "data", None) or []):
            raise HTTPException(status_code=409, detail="تعذر اعتماد الملف؛ أعد تحميل قائمة الوسائط.")
        preview = supabase.storage.from_("studio-media").create_signed_url(asset["storage_path"], 600)
        return {
            "asset_id": asset_id, "status": "ready",
            "media_type": asset["media_type"], "mime_type": asset["mime_type"],
            "size_bytes": asset["size_bytes"],
            "preview_url": preview.get("signedURL") or preview.get("signedUrl"),
            **public_properties(metadata),
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio media upload verification failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر التحقق من الملف المرفوع.") from exc


@app.get("/api/v1/studio/media", tags=["studio-media"])
def list_studio_media(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """List only ready media belonging to the authenticated owner."""
    user, supabase = context
    try:
        result = (
            supabase.table("studio_media_assets")
            .select("id,original_filename,media_type,mime_type,size_bytes,status,created_at,metadata")
            .eq("owner_user_id", str(user.id)).eq("status", "ready")
            .order("created_at", desc=True).limit(100).execute()
        )
        items = []
        for row in getattr(result, "data", None) or []:
            item = {key: value for key, value in row.items() if key != "metadata"}
            item.update(public_properties(row.get("metadata")))
            items.append(item)
        return {"items": items}
    except Exception as exc:
        logger.error("Studio media list failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تحميل مكتبة الوسائط.") from exc


@app.post("/api/v1/studio/media/{asset_id}/properties", tags=["studio-media"])
async def measure_studio_media(
    asset_id: str,
    response: Response,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Measure a ready file that has no stored measurements yet (uploaded before they existed)."""
    user, supabase = context
    response.headers["Cache-Control"] = "private, no-store"
    try:
        lookup = (
            supabase.table("studio_media_assets")
            .select("id,storage_path,mime_type,size_bytes,metadata")
            .eq("id", asset_id).eq("owner_user_id", str(user.id)).eq("status", "ready").limit(1).execute()
        )
        rows = getattr(lookup, "data", None) or []
        if len(rows) != 1:
            raise HTTPException(status_code=404, detail="ملف الوسائط غير موجود.")
        asset = rows[0]
        stored = public_properties(asset.get("metadata"))
        if stored["aspect_ratio"]:
            return {"asset_id": asset_id, **stored}
        signed = supabase.storage.from_("studio-media").create_signed_url(asset["storage_path"], 300)
        download_url = signed.get("signedURL") or signed.get("signedUrl")
        if not download_url:
            raise RuntimeError("Storage did not return a measurement URL.")
        try:
            measured = await probe_signed_url(download_url, str(asset["mime_type"]), int(asset["size_bytes"]))
        except MediaProbeError as probe_exc:
            logger.warning("Studio media could not be measured: %s", probe_exc.code)
            raise HTTPException(status_code=422, detail="تعذّر قياس مدة هذا الملف وأبعاده.") from None
        metadata = {**(asset.get("metadata") or {}), "properties": measured}
        (
            supabase.table("studio_media_assets")
            .update({"metadata": metadata, "updated_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", asset_id).eq("owner_user_id", str(user.id)).eq("status", "ready").execute()
        )
        return {"asset_id": asset_id, **public_properties(metadata)}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio media measurement failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذّر قياس الملف الآن. حاول مرة أخرى.") from exc


@app.get("/api/v1/studio/media/{asset_id}/download-url", tags=["studio-media"])
async def get_studio_media_download_url(
    asset_id: str,
    response: Response,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Create a short-lived download URL for one owner-owned private asset."""
    user, supabase = context
    response.headers["Cache-Control"] = "private, no-store"
    try:
        result = (
            supabase.table("studio_media_assets")
            .select("storage_path,mime_type,media_type,size_bytes")
            .eq("id", asset_id).eq("owner_user_id", str(user.id))
            .eq("status", "ready").limit(1).execute()
        )
        rows = getattr(result, "data", None) or []
        if len(rows) != 1:
            raise HTTPException(status_code=404, detail="ملف الوسائط غير موجود.")
        asset = rows[0]
        signed = supabase.storage.from_("studio-media").create_signed_url(asset["storage_path"], 600)
        return {
            "asset_id": asset_id,
            "download_url": signed.get("signedURL") or signed.get("signedUrl"),
            "expires_in": 600, "mime_type": asset["mime_type"],
            "media_type": asset["media_type"], "size_bytes": asset["size_bytes"],
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio media download URL creation failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تجهيز رابط الوسائط.") from exc


@app.delete("/api/v1/studio/media/{asset_id}", tags=["studio-media"])
async def delete_studio_media(
    asset_id: str,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Delete one ready owner-owned media object, refusing all durable references."""
    user, supabase = context
    owner_id = str(user.id)
    now = datetime.now(timezone.utc).isoformat()
    try:
        lookup = (
            supabase.table("studio_media_assets")
            .select("id,owner_user_id,storage_path,status")
            .eq("id", asset_id)
            .eq("owner_user_id", owner_id)
            .limit(1)
            .execute()
        )
        rows = getattr(lookup, "data", None) or []
        if len(rows) != 1:
            raise HTTPException(status_code=404, detail="ملف الوسائط غير موجود أو لا تملك صلاحية حذفه.")
        asset = rows[0]
        if asset.get("status") == "deleted":
            raise HTTPException(status_code=404, detail="تم حذف ملف الوسائط مسبقاً.")
        if asset.get("status") not in {"ready", "deleting"}:
            raise HTTPException(status_code=409, detail="لا يمكن حذف الملف أثناء الرفع أو التحقق منه.")

        reference_reason = _studio_media_asset_is_referenced(supabase, asset_id, with_reason=True)
        if reference_reason:
            raise HTTPException(status_code=409, detail=f"لا يمكن حذف الوسيط لأنه {reference_reason}.")

        if asset.get("status") == "ready":
            claimed = (
                supabase.table("studio_media_assets")
                .update({"status": "deleting", "updated_at": now})
                .eq("id", asset_id)
                .eq("owner_user_id", owner_id)
                .eq("status", "ready")
                .select("id")
                .execute()
            )
            if len(getattr(claimed, "data", None) or []) != 1:
                raise HTTPException(status_code=409, detail="تغيرت حالة الوسيط أثناء الحذف. حدّث المكتبة ثم أعد المحاولة.")

        # Re-check after the atomic claim; a failed reference lookup blocks deletion.
        reference_reason = _studio_media_asset_is_referenced(supabase, asset_id, with_reason=True)
        if reference_reason:
            supabase.table("studio_media_assets").update({
                "status": "ready", "updated_at": datetime.now(timezone.utc).isoformat()
            }).eq("id", asset_id).eq("owner_user_id", owner_id).eq("status", "deleting").execute()
            raise HTTPException(status_code=409, detail=f"لا يمكن حذف الوسيط لأنه {reference_reason}.")

        try:
            removed = supabase.storage.from_("studio-media").remove([asset["storage_path"]])
            remove_state = classify_storage_remove_result(removed, asset["storage_path"])
        except Exception as storage_exc:
            if is_storage_remove_not_found_exception(storage_exc):
                remove_state = "not_found_idempotent"
            else:
                logger.error("Studio media delete from Storage failed: %s", type(storage_exc).__name__)
                supabase.table("studio_media_assets").update({
                    "status": "ready", "updated_at": datetime.now(timezone.utc).isoformat()
                }).eq("id", asset_id).eq("owner_user_id", owner_id).eq("status", "deleting").execute()
                raise HTTPException(status_code=503, detail="تعذر حذف الملف من التخزين؛ لم نغيّر حالة الوسيط.") from storage_exc
        if remove_state not in {"removed", "not_found_idempotent"}:
            supabase.table("studio_media_assets").update({
                "status": "ready", "updated_at": datetime.now(timezone.utc).isoformat()
            }).eq("id", asset_id).eq("owner_user_id", owner_id).eq("status", "deleting").execute()
            raise HTTPException(status_code=503, detail="رفض التخزين تأكيد حذف الملف؛ بقي الوسيط في المكتبة.")

        retired = (
            supabase.table("studio_media_assets")
            .update({"status": "deleted", "updated_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", asset_id)
            .eq("owner_user_id", owner_id)
            .eq("status", "deleting")
            .select("id")
            .execute()
        )
        if len(getattr(retired, "data", None) or []) != 1:
            logger.error("Studio media Storage object removed but DB retirement did not confirm for asset %s", asset_id)
            raise HTTPException(status_code=503, detail="حُذف الملف من التخزين، لكن تعذر تحديث سجل المكتبة. أعد تحديث المكتبة.")
        return {"success": True, "asset_id": asset_id, "status": "deleted", "storage_already_missing": remove_state == "not_found_idempotent"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Studio media deletion failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر حذف الوسيط حالياً.") from exc




def _oauth_result_url(result: str) -> str:
    return f"/?oauth={result}"


@app.post("/api/v1/oauth/{platform}/start", tags=["oauth"])
async def start_oauth(
    platform: str,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, str]:
    """Create a short-lived owner-bound OAuth state and return a consent URL."""
    user, supabase = context
    if platform not in {"youtube", "facebook", "instagram"}:
        raise HTTPException(status_code=404, detail="Unsupported platform.")
    try:
        config = load_provider_config(platform)
        state_data = issue_oauth_state(
            supabase,
            owner_user_id=str(user.id),
            platform=platform,
            redirect_uri=config.redirect_uri,
        )
        authorization_url = build_authorization_url(config, state=state_data["state"])
        return {"authorization_url": authorization_url, "expires_at": state_data["expires_at"]}
    except (RuntimeError, ValueError) as exc:
        logger.warning("OAuth start unavailable for %s: %s", platform, type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"ربط {platform} غير مُهيّأ بعد على الخادم.",
        ) from exc
    except Exception as exc:
        logger.error("OAuth state creation failed for %s: %s", platform, type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر بدء الربط حالياً.") from exc


@app.get("/api/v1/oauth/{platform}/callback", include_in_schema=False)
async def oauth_callback(
    platform: str,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Consume a one-time OAuth state, exchange code, verify assets, encrypt and save."""
    if platform not in {"youtube", "facebook", "instagram"}:
        return RedirectResponse(_oauth_result_url("unsupported"), status_code=303)
    allowed_owner_ids = get_allowed_owner_ids()
    if error or not code or not state:
        return RedirectResponse(_oauth_result_url("cancelled"), status_code=303)

    try:
        config = load_provider_config(platform)
        supabase = get_supabase_client()
        digest = hash_oauth_state(state)
        lookup = (
            supabase.table("oauth_states")
            .select("owner_user_id,platform,redirect_uri,expires_at,consumed_at")
            .eq("state_hash", digest)
            .eq("platform", platform)
            .limit(1)
            .execute()
        )
        candidates = getattr(lookup, "data", None) or []
        if len(candidates) != 1:
            return RedirectResponse(_oauth_result_url("invalid_state"), status_code=303)
        candidate = candidates[0]
        if candidate.get("consumed_at") is not None:
            return RedirectResponse(_oauth_result_url("invalid_state"), status_code=303)
        owner_id = str(candidate.get("owner_user_id") or "")
        consumed = consume_oauth_state(
            supabase,
            state=state,
            owner_user_id=owner_id,
            platform=platform,
            redirect_uri=config.redirect_uri,
        )
        if not consumed:
            return RedirectResponse(_oauth_result_url("invalid_state"), status_code=303)
        if normalize_auth_user_id(owner_id) not in allowed_owner_ids:
            return RedirectResponse(_oauth_result_url("access_denied"), status_code=303)

        token_data = await exchange_authorization_code(config, code=code)
        vault = TokenVault()
        expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=token_data["expires_in"])
            if token_data.get("expires_in") else None
        )
        scope_text = token_data.get("scope") or ""
        scopes = [item for item in scope_text.replace(",", " ").split() if item]

        rows: list[dict[str, Any]] = []
        if platform == "youtube":
            verified = await verify_youtube_identity(token_data["access_token"])
            if verified["status"] != "connected" or not verified["accounts"]:
                return RedirectResponse(_oauth_result_url("no_assets"), status_code=303)
            existing_result = (
                supabase.table("platform_connections")
                .select("external_account_id,refresh_token_ciphertext")
                .eq("owner_user_id", owner_id)
                .eq("platform", "youtube")
                .execute()
            )
            existing_refresh = {
                item["external_account_id"]: item.get("refresh_token_ciphertext")
                for item in (getattr(existing_result, "data", None) or [])
            }
            for account in verified["accounts"]:
                rows.append({
                    "owner_user_id": owner_id,
                    "platform": "youtube",
                    "external_account_id": account["external_account_id"],
                    "account_name": account["account_name"],
                    "connection_status": "connected",
                    "access_token_ciphertext": vault.encrypt(token_data["access_token"]),
                    "refresh_token_ciphertext": vault.encrypt(token_data["refresh_token"]) if token_data.get("refresh_token") else existing_refresh.get(account["external_account_id"]),
                    "token_expires_at": expires_at.isoformat() if expires_at else None,
                    "granted_scopes": scopes,
                    "metadata": {},
                    "last_verified_at": datetime.now(timezone.utc).isoformat(),
                    "last_error_code": None,
                })
        elif platform == "instagram":
            graph_version = config.graph_version or ""
            verified = await verify_instagram_unified_assets(
                token_data["access_token"], graph_version
            )
            if verified["status"] != "connected":
                return RedirectResponse(_oauth_result_url("no_instagram"), status_code=303)
            permissions = verified.get("permissions") or []
            granted = {
                item.get("permission")
                for item in permissions
                if item.get("status") == "granted"
            }
            from .provider_verification import missing_meta_permissions
            missing_permissions = missing_meta_permissions(permissions, "instagram")
            if missing_permissions:
                logger.warning(
                    "Meta Unified Login missing required publish permissions for instagram: %s",
                    ",".join(missing_permissions),
                )
                return RedirectResponse(_oauth_result_url("missing_permissions"), status_code=303)
            scopes = sorted(item for item in granted if item)
            for account in verified["instagram_accounts"]:
                if not _is_approved_meta_account("instagram", account.get("external_account_id")):
                    continue
                rows.append({
                    "owner_user_id": owner_id,
                    "platform": "instagram",
                    "external_account_id": account["external_account_id"],
                    "account_name": account["account_name"],
                    "connection_status": "connected",
                    "access_token_ciphertext": vault.encrypt(token_data["access_token"]),
                    "refresh_token_ciphertext": None,
                    "token_expires_at": expires_at.isoformat() if expires_at else None,
                    "granted_scopes": scopes,
                    "metadata": {"login_method": "instagram_unified"},
                    "last_verified_at": datetime.now(timezone.utc).isoformat(),
                    "last_error_code": None,
                })
        else:
            graph_version = config.graph_version or ""
            verified = await verify_meta_assets(token_data["access_token"], graph_version, token_encryptor=vault.encrypt)
            if verified["status"] != "connected":
                return RedirectResponse(_oauth_result_url("no_assets"), status_code=303)
            from .provider_verification import missing_meta_permissions
            missing_permissions = missing_meta_permissions(
                verified.get("permissions") or [], "facebook"
            )
            if missing_permissions:
                logger.warning(
                    "Meta OAuth missing required read permissions for facebook: %s",
                    ",".join(missing_permissions),
                )
                return RedirectResponse(_oauth_result_url("missing_permissions"), status_code=303)
            scopes = sorted(
                item["permission"]
                for item in (verified.get("permissions") or [])
                if item.get("status") == "granted" and item.get("permission")
            )
            for page in verified["facebook_pages"]:
                if not _is_approved_meta_account("facebook", page.get("external_account_id")):
                    continue
                page_token_ciphertext = page.get("_page_access_token_ciphertext") or vault.encrypt(token_data["access_token"])
                rows.append({
                    "owner_user_id": owner_id,
                    "platform": "facebook",
                    "external_account_id": page["external_account_id"],
                    "account_name": page["account_name"],
                    "connection_status": "connected",
                    "access_token_ciphertext": page_token_ciphertext,
                    "refresh_token_ciphertext": None,
                    "token_expires_at": expires_at.isoformat() if expires_at else None,
                    "granted_scopes": scopes,
                    "metadata": {"tasks": page.get("tasks", [])},
                    "last_verified_at": datetime.now(timezone.utc).isoformat(),
                    "last_error_code": None,
                })

        if not rows:
            logger.warning("OAuth callback for %s completed with zero saved connection rows.", platform)
            return RedirectResponse(_oauth_result_url("no_assets"), status_code=303)
        supabase.table("platform_connections").upsert(
            rows,
            on_conflict="owner_user_id,platform,external_account_id",
        ).execute()
        invalidate_verification_cache(owner_id, platform)
        return RedirectResponse(_oauth_result_url("success"), status_code=303)
    except HTTPException:
        return RedirectResponse(_oauth_result_url("server_error"), status_code=303)
    except Exception as exc:
        logger.error("OAuth callback failed for %s: %s", platform, type(exc).__name__)
        return RedirectResponse(_oauth_result_url("server_error"), status_code=303)
