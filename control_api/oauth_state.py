"""Single-use OAuth state storage and validation.

Only a SHA-256 digest is persisted. The raw state is returned once to the
authorization redirect builder and must never be logged or returned later.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from typing import Any

SUPPORTED_PLATFORMS = frozenset({"youtube", "facebook", "instagram"})
DEFAULT_TTL_SECONDS = 600


def _utc_now(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError("OAuth timestamps must be timezone-aware.")
    return value.astimezone(timezone.utc)


def validate_redirect_uri(redirect_uri: str) -> str:
    """Reject unsafe or malformed callback URLs; caller must allowlist exact URI."""
    if not isinstance(redirect_uri, str) or not redirect_uri:
        raise ValueError("A configured redirect URI is required.")
    parsed = urlsplit(redirect_uri)
    if parsed.username or parsed.password or parsed.fragment or not parsed.hostname:
        raise ValueError("The redirect URI is invalid.")
    if parsed.scheme != "https":
        raise ValueError("OAuth redirect URIs must use HTTPS.")
    return redirect_uri


def hash_oauth_state(state: str) -> str:
    if not isinstance(state, str) or len(state) < 32:
        raise ValueError("OAuth state is invalid.")
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def issue_oauth_state(
    supabase: Any,
    *,
    owner_user_id: str,
    platform: str,
    redirect_uri: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: datetime | None = None,
) -> dict[str, str]:
    """Persist state digest with owner/provider/callback binding and short TTL."""
    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError("Unsupported OAuth platform.")
    if not owner_user_id:
        raise ValueError("An authenticated owner is required.")
    if not 60 <= ttl_seconds <= 900:
        raise ValueError("OAuth state lifetime must be between 60 and 900 seconds.")
    callback = validate_redirect_uri(redirect_uri)
    issued_at = _utc_now(now)
    expires_at = issued_at + timedelta(seconds=ttl_seconds)
    raw_state = secrets.token_urlsafe(32)
    digest = hash_oauth_state(raw_state)
    supabase.table("oauth_states").insert({
        "state_hash": digest,
        "owner_user_id": owner_user_id,
        "platform": platform,
        "redirect_uri": callback,
        "expires_at": expires_at.isoformat(),
    }).execute()
    return {"state": raw_state, "expires_at": expires_at.isoformat()}


def consume_oauth_state(
    supabase: Any,
    *,
    state: str,
    owner_user_id: str,
    platform: str,
    redirect_uri: str,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Atomically consume a matching, unexpired state exactly once.

    The conditional UPDATE is the replay barrier: concurrent callbacks cannot
    both consume the same row. A missing/expired/mismatched state returns None.
    """
    if platform not in SUPPORTED_PLATFORMS or not owner_user_id:
        return None
    callback = validate_redirect_uri(redirect_uri)
    current = _utc_now(now).isoformat()
    digest = hash_oauth_state(state)
    result = (
        supabase.table("oauth_states")
        .update({"consumed_at": current})
        .eq("state_hash", digest)
        .eq("owner_user_id", owner_user_id)
        .eq("platform", platform)
        .eq("redirect_uri", callback)
        .is_("consumed_at", "null")
        .gt("expires_at", current)
        .select("owner_user_id,platform,redirect_uri,expires_at")
        .execute()
    )
    rows = getattr(result, "data", None) or []
    if len(rows) != 1:
        return None
    row = rows[0]
    # Defensive binding check even though all values are part of UPDATE filters.
    if not (
        hmac.compare_digest(str(row.get("owner_user_id", "")), owner_user_id)
        and row.get("platform") == platform
        and row.get("redirect_uri") == callback
    ):
        return None
    return row
