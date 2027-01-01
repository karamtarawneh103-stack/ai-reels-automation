from __future__ import annotations

import asyncio
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import HTTPException, status

from .meta_graph import configured_graph_version
from .provider_verification import (
    verify_facebook_page_identity,
    verify_instagram_account_identity,
    verify_youtube_identity,
)
from .token_vault import TokenVault
from .youtube_auth import YouTubeTokenRefreshError, ensure_fresh_youtube_access_token

FACEBOOK_PAGE_ID = "1626432154290530"
VERIFICATION_TTL_SECONDS = 900
TEMP_ERROR_TTL_SECONDS = 30
TOKEN_EXPIRY_SAFETY_SECONDS = 60
SUPPORTED_PLATFORMS = frozenset({"youtube", "facebook", "instagram"})

_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def create_provider_http_client() -> httpx.AsyncClient:
    """Create a no-retry provider client with a strict five-second timeout."""
    return httpx.AsyncClient(timeout=5.0)


def reset_verification_state() -> None:
    """Clear process-local verification state; intended for tests and controlled invalidation."""
    _CACHE.clear()
    with _LOCKS_GUARD:
        _LOCKS.clear()


def invalidate_verification_cache(owner_id: Any, platform: str | None = None) -> None:
    """Invalidate one owner's verification cache after OAuth or disconnect changes."""
    normalized_owner = _normalize_owner_id(owner_id)
    if not normalized_owner:
        return
    for key in list(_CACHE):
        if key[0] == normalized_owner and (platform is None or key[1] == platform):
            _CACHE.pop(key, None)


def _normalize_owner_id(value: Any) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return ""


def _lock_for(key: tuple[str, str]) -> asyncio.Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _LOCKS[key] = lock
        return lock


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _build_result(
    platform: str,
    connection_state: str,
    *,
    checked_at: datetime | None = None,
    cached: bool = False,
    ttl_seconds: int = VERIFICATION_TTL_SECONDS,
    error_code: str | None = None,
    external_account_id: str | None = None,
    account_name: str | None = None,
    persisted: bool = True,
) -> dict[str, Any]:
    return {
        "platform": platform,
        "connection_state": connection_state,
        "publish_capability": "disabled_by_config",
        "checked_at": (checked_at or _now()).isoformat(),
        "ttl_seconds": max(0, int(ttl_seconds)),
        "cached": bool(cached),
        "error_code": error_code,
        "external_account_id": external_account_id,
        "account_name": account_name,
        "persisted": bool(persisted),
    }


def _cache_result(key: tuple[str, str], result: dict[str, Any], ttl_seconds: int) -> None:
    _CACHE[key] = (time.monotonic() + max(0, ttl_seconds), dict(result))


def _get_memory_cache(key: tuple[str, str]) -> dict[str, Any] | None:
    entry = _CACHE.get(key)
    if entry is None:
        return None
    expires_at, cached_result = entry
    remaining = int(expires_at - time.monotonic())
    if remaining <= 0:
        _CACHE.pop(key, None)
        return None
    result = dict(cached_result)
    result["cached"] = True
    result["ttl_seconds"] = remaining
    return result


def _restore_database_cache(row: dict[str, Any], platform: str) -> dict[str, Any] | None:
    now = _now()
    status_value = str(row.get("connection_status") or "")
    last_error = row.get("last_error_code")
    checked_at = _parse_timestamp(row.get("last_verified_at"))
    external_id = str(row.get("external_account_id") or "") or None
    account_name = str(row.get("account_name") or "") or None

    if status_value == "revoked":
        return _build_result(
            platform, "disconnected", checked_at=checked_at or now,
            cached=True, error_code="user_disconnected",
            external_account_id=external_id, account_name=account_name,
        )

    if status_value == "reauthorization_required":
        return _build_result(
            platform, "needs_reconnect", checked_at=checked_at or now,
            cached=True, error_code=str(last_error or "invalid_or_expired_token"),
            external_account_id=external_id, account_name=account_name,
        )

    if status_value != "connected" or checked_at is None:
        return None

    age = (now - checked_at).total_seconds()
    if age < 0 or age >= VERIFICATION_TTL_SECONDS:
        return None

    expiry = _parse_timestamp(row.get("token_expires_at"))
    if expiry is not None and expiry <= now + timedelta(seconds=TOKEN_EXPIRY_SAFETY_SECONDS):
        return None

    state_by_error = {
        "provider_permission_denied": "permission_missing",
        "asset_not_found": "asset_unavailable",
        "asset_id_mismatch": "asset_unavailable",
        "asset_id_missing": "asset_unavailable",
    }
    if last_error:
        state = state_by_error.get(str(last_error))
        if state is None:
            return None
        return _build_result(
            platform, state, checked_at=checked_at, cached=True,
            ttl_seconds=int(VERIFICATION_TTL_SECONDS - age),
            error_code=str(last_error), external_account_id=external_id,
            account_name=account_name,
        )

    return _build_result(
        platform, "verified", checked_at=checked_at, cached=True,
        ttl_seconds=int(VERIFICATION_TTL_SECONDS - age),
        external_account_id=external_id, account_name=account_name,
    )


def _load_connection(supabase: Any, owner_id: str, platform: str) -> dict[str, Any] | None:
    query = (
        supabase.table("platform_connections")
        .select(
            "id,owner_user_id,platform,external_account_id,account_name,connection_status,"
            "access_token_ciphertext,refresh_token_ciphertext,token_expires_at,"
            "last_verified_at,last_error_code"
        )
        .eq("owner_user_id", owner_id)
        .eq("platform", platform)
    )
    if platform == "facebook":
        query = query.eq("external_account_id", FACEBOOK_PAGE_ID)
    result = query.order("created_at", desc=True).limit(1).execute()
    rows = getattr(result, "data", None) or []
    return dict(rows[0]) if rows else None


def _persist_result(
    supabase: Any,
    row: dict[str, Any],
    *,
    connection_state: str,
    error_code: str | None,
    checked_at: datetime,
) -> bool:
    update: dict[str, Any] = {
        "last_verified_at": checked_at.isoformat(),
        "last_error_code": error_code,
    }
    if connection_state == "verified":
        update["connection_status"] = "connected"
    elif connection_state == "needs_reconnect":
        update["connection_status"] = "reauthorization_required"
    try:
        (
            supabase.table("platform_connections")
            .update(update)
            .eq("id", row["id"])
            .eq("owner_user_id", row["owner_user_id"])
            .execute()
        )
        return True
    except Exception:
        return False


async def _provider_check(
    platform: str,
    row: dict[str, Any],
    access_token: str,
) -> dict[str, Any]:
    external_id = str(row.get("external_account_id") or "").strip()
    if not external_id:
        return {
            "connection_state": "asset_unavailable",
            "error_code": "asset_id_missing",
            "account_name": row.get("account_name"),
        }
    async with create_provider_http_client() as http:
        if platform == "youtube":
            result = await verify_youtube_identity(access_token, client=http)
            provider_status = result.get("status")
            if provider_status == "connected":
                accounts = result.get("accounts") or []
                match = next(
                    (
                        account for account in accounts
                        if str(account.get("external_account_id") or "") == str(row.get("external_account_id") or "")
                    ),
                    None,
                )
                if match is None:
                    return {
                        "connection_state": "asset_unavailable",
                        "error_code": "asset_not_found",
                        "account_name": row.get("account_name"),
                    }
                return {
                    "connection_state": "verified",
                    "error_code": None,
                    "account_name": match.get("account_name") or row.get("account_name"),
                }
            if provider_status == "reauthorization_required":
                return {"connection_state": "needs_reconnect", "error_code": result.get("error_code") or "invalid_or_expired_token"}
            if provider_status == "permission_missing":
                return {"connection_state": "permission_missing", "error_code": result.get("error_code") or "provider_permission_denied"}
            if provider_status == "no_channel":
                return {"connection_state": "asset_unavailable", "error_code": "asset_not_found"}
            return {"connection_state": "temp_error", "error_code": result.get("error_code") or "provider_request_failed"}

        graph_version = configured_graph_version()
        if graph_version is None:
            return {"connection_state": "temp_error", "error_code": "provider_config_missing"}

        if platform == "facebook":
            result = await verify_facebook_page_identity(
                access_token, graph_version, external_id, client=http
            )
        else:
            result = await verify_instagram_account_identity(
                access_token, graph_version, external_id, client=http
            )
        return {
            "connection_state": result.get("status") or "temp_error",
            "error_code": result.get("error_code"),
            "account_name": result.get("account_name") or row.get("account_name"),
        }


async def verify_account_connection(
    owner_id: Any,
    platform: str,
    supabase: Any,
) -> dict[str, Any]:
    """Verify one saved connection on explicit request, with per-owner/platform TTL."""
    if platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unsupported platform.")
    normalized_owner = _normalize_owner_id(owner_id)
    if not normalized_owner:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid owner identity.")

    key = (normalized_owner, platform)
    cached = _get_memory_cache(key)
    if cached is not None:
        return cached

    lock = _lock_for(key)
    async with lock:
        cached = _get_memory_cache(key)
        if cached is not None:
            return cached

        try:
            row = _load_connection(supabase, normalized_owner, platform)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to load the selected account connection.",
            ) from exc

        if row is None:
            result = _build_result(platform, "disconnected", cached=False, error_code="connection_not_found", persisted=False)
            _cache_result(key, result, VERIFICATION_TTL_SECONDS)
            return result

        external_id = str(row.get("external_account_id") or "") or None
        account_name = str(row.get("account_name") or "") or None
        connection_status = str(row.get("connection_status") or "")

        if connection_status == "revoked":
            result = _build_result(
                platform, "disconnected", cached=False, error_code="user_disconnected",
                external_account_id=external_id, account_name=account_name,
            )
            _cache_result(key, result, VERIFICATION_TTL_SECONDS)
            return result

        if connection_status == "reauthorization_required":
            result = _build_result(
                platform, "needs_reconnect",
                checked_at=_parse_timestamp(row.get("last_verified_at")) or _now(),
                cached=False, error_code=str(row.get("last_error_code") or "invalid_or_expired_token"),
                external_account_id=external_id, account_name=account_name,
            )
            _cache_result(key, result, VERIFICATION_TTL_SECONDS)
            return result

        database_cached = _restore_database_cache(row, platform)
        if database_cached is not None:
            remaining = int(database_cached.get("ttl_seconds") or VERIFICATION_TTL_SECONDS)
            _cache_result(key, database_cached, remaining)
            return database_cached

        now = _now()
        if not external_id:
            persisted = _persist_result(
                supabase, row, connection_state="asset_unavailable",
                error_code="asset_id_missing", checked_at=now,
            )
            result = _build_result(
                platform, "asset_unavailable", checked_at=now, cached=False,
                error_code="asset_id_missing", external_account_id=None,
                account_name=account_name, persisted=persisted,
            )
            _cache_result(key, result, VERIFICATION_TTL_SECONDS)
            return result

        access_token: str | None = None
        expiry = _parse_timestamp(row.get("token_expires_at"))
        if expiry is not None and expiry <= now + timedelta(seconds=TOKEN_EXPIRY_SAFETY_SECONDS):
            has_refresh = bool(row.get("refresh_token_ciphertext"))
            if platform == "youtube" and has_refresh:
                try:
                    vault = TokenVault()
                    access_token = await ensure_fresh_youtube_access_token(
                        supabase=supabase,
                        vault=vault,
                        connection=row,
                        owner_user_id=owner_id,
                        require_refresh_token=True,
                    )
                except YouTubeTokenRefreshError as exc:
                    if exc.retryable or exc.error_code == "provider_config_missing":
                        result = _build_result(
                            platform, "temp_error", checked_at=now, cached=False,
                            ttl_seconds=TEMP_ERROR_TTL_SECONDS,
                            error_code=exc.error_code,
                            external_account_id=external_id, account_name=account_name,
                            persisted=False,
                        )
                        _cache_result(key, result, TEMP_ERROR_TTL_SECONDS)
                        return result
                    persisted = _persist_result(
                        supabase, row, connection_state="needs_reconnect",
                        error_code=exc.error_code, checked_at=now,
                    )
                    result = _build_result(
                        platform, "needs_reconnect", checked_at=now, cached=False,
                        error_code=exc.error_code, external_account_id=external_id,
                        account_name=account_name, persisted=persisted,
                    )
                    _cache_result(key, result, VERIFICATION_TTL_SECONDS)
                    return result
                except Exception:
                    result = _build_result(
                        platform, "temp_error", checked_at=now, cached=False,
                        ttl_seconds=TEMP_ERROR_TTL_SECONDS,
                        error_code="token_decryption_unavailable",
                        external_account_id=external_id, account_name=account_name,
                        persisted=False,
                    )
                    _cache_result(key, result, TEMP_ERROR_TTL_SECONDS)
                    return result
            else:
                error_code = "invalid_or_expired_token"
                persisted = _persist_result(
                    supabase, row, connection_state="needs_reconnect",
                    error_code=error_code, checked_at=now,
                )
                result = _build_result(
                    platform, "needs_reconnect", checked_at=now, cached=False,
                    error_code=error_code, external_account_id=external_id,
                    account_name=account_name, persisted=persisted,
                )
                _cache_result(key, result, VERIFICATION_TTL_SECONDS)
                return result

        if access_token is None:
            ciphertext = str(row.get("access_token_ciphertext") or "")
            if not ciphertext:
                persisted = _persist_result(
                    supabase, row, connection_state="needs_reconnect",
                    error_code="missing_access_token", checked_at=now,
                )
                result = _build_result(
                    platform, "needs_reconnect", checked_at=now, cached=False,
                    error_code="missing_access_token", external_account_id=external_id,
                    account_name=account_name, persisted=persisted,
                )
                _cache_result(key, result, VERIFICATION_TTL_SECONDS)
                return result

            try:
                access_token = TokenVault().decrypt(ciphertext)
            except Exception:
                result = _build_result(
                    platform, "temp_error", checked_at=now, cached=False,
                    ttl_seconds=TEMP_ERROR_TTL_SECONDS,
                    error_code="token_decryption_unavailable",
                    external_account_id=external_id, account_name=account_name,
                    persisted=False,
                )
                _cache_result(key, result, TEMP_ERROR_TTL_SECONDS)
                return result

        try:
            provider_result = await _provider_check(platform, row, access_token)
        except httpx.TimeoutException:
            provider_result = {"connection_state": "temp_error", "error_code": "provider_timeout"}
        except httpx.RequestError:
            provider_result = {"connection_state": "temp_error", "error_code": "provider_network_error"}
        except Exception:
            provider_result = {"connection_state": "temp_error", "error_code": "verification_internal_error"}

        state = str(provider_result.get("connection_state") or "temp_error")
        if state not in {"verified", "needs_reconnect", "permission_missing", "asset_unavailable", "temp_error"}:
            state = "temp_error"
        error_code = provider_result.get("error_code")
        checked_at = _now()
        persisted = False
        ttl = TEMP_ERROR_TTL_SECONDS if state == "temp_error" else VERIFICATION_TTL_SECONDS
        if state != "temp_error":
            persisted = _persist_result(
                supabase, row, connection_state=state,
                error_code=error_code, checked_at=checked_at,
            )

        result = _build_result(
            platform, state, checked_at=checked_at, cached=False,
            ttl_seconds=ttl, error_code=error_code,
            external_account_id=external_id,
            account_name=provider_result.get("account_name") or account_name,
            persisted=persisted,
        )
        _cache_result(key, result, ttl)
        return result
