"""HT STUDIO CONTROL API.

Read-only account status API. Platform credentials remain server-side.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from pathlib import Path

from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi import Depends, FastAPI, HTTPException, Request, status
import httpx
from supabase import Client, create_client

from .oauth_providers import build_authorization_url, exchange_authorization_code, load_provider_config
from .oauth_state import consume_oauth_state, hash_oauth_state, issue_oauth_state
from .provider_verification import verify_instagram_unified_assets, verify_meta_assets, verify_youtube_identity
from .token_vault import TokenVault
from .preflight import build_platform_capabilities, evaluate_studio_preflight
from .studio_models import StudioPostPayload
from .studio_simulation import build_studio_simulation

logger = logging.getLogger(__name__)

app = FastAPI(
    title="HT STUDIO CONTROL API",
    version="0.3.0",
    description=(
        "Authenticated, owner-scoped account status for YouTube, "
        "OAuth-connected YouTube, Facebook Pages, and Instagram account status. No publishing actions are exposed."
    ),
    docs_url="/api/docs",
    redoc_url=None,
)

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


def get_supabase_client() -> Client:
    """Create a server-side Supabase client; never return its credentials."""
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
    try:
        return create_client(url, service_key)
    except Exception as exc:
        logger.error("Supabase client initialization failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account service is unavailable.",
        ) from exc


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
        logger.info("Supabase access-token validation failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    """Serve the browser-based HT STUDIO control dashboard."""
    return FileResponse(Path(__file__).with_name("dashboard.html"), media_type="text/html")


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    """Return process liveness without exposing configuration or secrets."""
    return {
        "status": "ok",
        "service": "ht-studio-control-api",
        "mode": "read-only",
    }


@app.get("/api/v1/connections", tags=["connections"])
async def list_connections(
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
        visible_rows = [row for row in rows if row.get("platform") != "facebook" or row.get("external_account_id") == "1626432154290530"]
        return {"connections": visible_rows, "count": len(visible_rows)}
    except Exception as exc:
        logger.error(
            "Owner-scoped connection lookup failed for user %s: %s",
            user.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to load account connections.",
        ) from exc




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
        return {"success": True, "connection_id": connection_id, "status": "revoked"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Connection disconnect failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر إلغاء الربط حالياً.") from exc


@app.get("/api/v1/platform-stats", tags=["statistics"])
async def get_platform_stats(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Fetch only provider-exposed, real account counters; missing permissions stay explicit."""
    user, supabase = context
    try:
        result = (
            supabase.table("platform_connections")
            .select("id,platform,external_account_id,account_name,access_token_ciphertext")
            .eq("owner_user_id", user.id)
            .eq("connection_status", "connected")
            .in_("platform", ["facebook", "instagram"])
            .execute()
        )
        connections = getattr(result, "data", None) or []
    except Exception as exc:
        logger.error("Platform stats connection lookup failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تحميل الاتصالات.") from exc

    version = os.getenv("META_GRAPH_VERSION", "").strip()
    stats: dict[str, Any] = {}
    async with httpx.AsyncClient(timeout=20.0) as http:
        for connection in connections:
            platform = connection.get("platform")
            account_id = str(connection.get("external_account_id") or "")
            if platform == "facebook" and account_id != "1626432154290530":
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
        result = (
            supabase.table("platform_connections")
            .select("id,external_account_id,account_name,access_token_ciphertext")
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
        access_token = TokenVault().decrypt(connection["access_token_ciphertext"])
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
        logger.error("YouTube channel lookup failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="تعذر تحميل بيانات قناة YouTube حالياً.") from exc



@app.get("/api/v1/content", tags=["content"])
async def list_platform_content(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Aggregate real, read-only recent content from connected YouTube, Facebook and Instagram accounts."""
    user, supabase = context
    try:
        result = (
            supabase.table("platform_connections")
            .select("id,platform,external_account_id,account_name,access_token_ciphertext,connection_status")
            .eq("owner_user_id", user.id)
            .eq("connection_status", "connected")
            .in_("platform", ["youtube", "facebook", "instagram"])
            .order("created_at", desc=True)
            .execute()
        )
        connections = getattr(result, "data", None) or []
    except Exception as exc:
        logger.error("Content connection lookup failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="Unable to load connected content sources.") from exc

    vault = TokenVault()
    graph_version = os.getenv("META_GRAPH_VERSION", "").strip()
    items: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=20.0) as http:
        for connection in connections:
            platform = str(connection.get("platform") or "")
            account_id = str(connection.get("external_account_id") or "")
            account_name = str(connection.get("account_name") or account_id)
            source = {"platform": platform, "account_id": account_id, "account_name": account_name}
            try:
                token = vault.decrypt(str(connection.get("access_token_ciphertext") or ""))
                if platform == "youtube":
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
                    count = 0
                    for entry in rows if isinstance(rows, list) else []:
                        snippet = entry.get("snippet") or {}
                        details = entry.get("contentDetails") or {}
                        resource = snippet.get("resourceId") or {}
                        video_id = str(resource.get("videoId") or details.get("videoId") or "")
                        if not video_id:
                            continue
                        items.append({
                            "id": video_id, "platform": "youtube", "account_id": account_id,
                            "account_name": account_name, "text": snippet.get("title"),
                            "description": snippet.get("description"),
                            "created_at": details.get("videoPublishedAt") or snippet.get("publishedAt"),
                            "permalink": f"https://www.youtube.com/watch?v={video_id}",
                            "media_type": "video",
                            "media_url": ((snippet.get("thumbnails") or {}).get("high") or
                                          (snippet.get("thumbnails") or {}).get("medium") or {}).get("url"),
                        })
                        count += 1
                    sources.append({**source, "status": "available", "items_returned": count})
                    continue

                if platform not in {"facebook", "instagram"}:
                    continue
                if platform == "facebook" and account_id != "1626432154290530":
                    continue
                if not graph_version:
                    sources.append({**source, "status": "unavailable", "reason": "meta_graph_version_not_configured"})
                    continue
                if platform == "facebook":
                    response = await http.get(
                        f"https://graph.facebook.com/{graph_version}/{account_id}/posts",
                        params={"fields": "id,message,created_time,permalink_url,attachments{media,type,url,target}", "limit": 100},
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
                    items.append({
                        "id": str(entry["id"]), "platform": platform, "account_id": account_id,
                        "account_name": account_name,
                        "text": entry.get("message") if platform == "facebook" else entry.get("caption"),
                        "created_at": entry.get("created_time") if platform == "facebook" else entry.get("timestamp"),
                        "permalink": entry.get("permalink_url") if platform == "facebook" else entry.get("permalink"),
                        "media_type": entry.get("media_type") if platform == "instagram" else (attachment.get("media_type") or attachment.get("type")),
                        "media_url": media_url,
                        "media_embed_url": (attachment.get("target") or {}).get("url") or attachment.get("url") or entry.get("permalink_url"),
                        "like_count": entry.get("like_count"),
                        "comments_count": entry.get("comments_count"),
                    })
                    count += 1
                sources.append({**source, "status": "available", "items_returned": count})
            except Exception as exc:
                logger.warning("Content fetch failed for %s account %s: %s", platform, account_id, type(exc).__name__)
                sources.append({**source, "status": "unavailable"})

    items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {"items": items, "count": len(items), "sources": sources, "read_only": True}



async def _load_studio_connections(supabase: Client, owner_user_id: str) -> list[dict[str, Any]]:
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
        logger.error("Studio capabilities lookup failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="Unable to load studio capabilities.") from exc


@app.post("/api/v1/studio/preflight", tags=["studio"])
async def studio_preflight(
    payload: StudioPostPayload,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Validate content and actual owner-scoped scopes; never writes or publishes."""
    user, supabase = context
    try:
        connections = await _load_studio_connections(supabase, str(user.id))
        return evaluate_studio_preflight(payload, connections).model_dump(mode="json")
    except Exception as exc:
        logger.error("Studio preflight failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="Unable to complete studio preflight.") from exc


@app.post("/api/v1/studio/dry-run", tags=["studio"])
async def studio_dry_run(
    payload: StudioPostPayload,
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Run an isolated, deterministic simulation; no platform calls or database writes."""
    user, supabase = context
    try:
        connections = await _load_studio_connections(supabase, str(user.id))
        return build_studio_simulation(payload, connections).model_dump(mode="json")
    except Exception as exc:
        logger.error("Studio dry-run simulation failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="Unable to complete studio simulation.") from exc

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
            if "instagram_basic" not in granted:
                logger.warning("Meta Unified Login missing instagram_basic read permission")
                return RedirectResponse(_oauth_result_url("missing_permissions"), status_code=303)
            scopes = sorted(item for item in granted if item)
            for account in verified["instagram_accounts"]:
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
                if str(page.get("external_account_id") or "") != "1626432154290530":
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

        if rows:
            supabase.table("platform_connections").upsert(
                rows,
                on_conflict="owner_user_id,platform,external_account_id",
            ).execute()
        return RedirectResponse(_oauth_result_url("success"), status_code=303)
    except HTTPException:
        return RedirectResponse(_oauth_result_url("server_error"), status_code=303)
    except Exception as exc:
        logger.error("OAuth callback failed for %s: %s", platform, type(exc).__name__)
        return RedirectResponse(_oauth_result_url("server_error"), status_code=303)
