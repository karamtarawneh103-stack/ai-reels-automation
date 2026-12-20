"""Secure YouTube OAuth 2.0 refresh-token renewal helpers.

Never logs or echoes tokens or raw provider error bodies.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .oauth_providers import GOOGLE_TOKEN_URL, OAuthProviderConfig

TOKEN_EXPIRY_BUFFER_SECONDS = 300


class YouTubeTokenRefreshError(RuntimeError):
    """Safe, redacted error raised when a YouTube access token cannot be renewed."""

    def __init__(self, error_code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable


def _parse_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def is_token_expiring(
    token_expires_at: Any,
    *,
    now: datetime | None = None,
    buffer_seconds: int = TOKEN_EXPIRY_BUFFER_SECONDS,
) -> bool:
    """Return True if expiry is missing, unparseable, past, or within buffer_seconds."""
    expires = _parse_utc(token_expires_at)
    if expires is None:
        return True
    current = _parse_utc(now) or datetime.now(timezone.utc)
    return expires <= current + timedelta(seconds=max(0, int(buffer_seconds)))


async def refresh_youtube_access_token(
    config: OAuthProviderConfig,
    *,
    refresh_token: str | None,
    client: httpx.AsyncClient | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Exchange a stored YouTube refresh_token for a fresh access_token.

    Callers are responsible for encrypting the returned access_token via TokenVault
    before persisting it to platform_connections.
    """
    if config.platform != "youtube":
        raise YouTubeTokenRefreshError("invalid_platform", "Unsupported platform for Google token refresh.")
    if not isinstance(refresh_token, str) or not refresh_token.strip():
        raise YouTubeTokenRefreshError(
            "missing_refresh_token",
            "YouTube refresh token is missing; owner must re-authorize the channel.",
        )

    data = {
        "client_id": config.client_id,
        "client_secret": config.client_secret,
        "refresh_token": refresh_token.strip(),
        "grant_type": "refresh_token",
    }

    async def send(http: httpx.AsyncClient) -> dict[str, Any]:
        try:
            response = await http.post(GOOGLE_TOKEN_URL, data=data)
        except httpx.HTTPError as exc:
            raise YouTubeTokenRefreshError(
                "network_error",
                "Unable to reach Google token endpoint.",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            error_code = "provider_rejected"
            retryable = response.status_code >= 500 or response.status_code == 429
            try:
                err_payload = response.json()
                if isinstance(err_payload, dict) and err_payload.get("error") == "invalid_grant":
                    error_code = "invalid_grant"
                    retryable = False
            except ValueError:
                pass
            raise YouTubeTokenRefreshError(
                error_code,
                "Google rejected the YouTube token refresh request.",
                retryable=retryable,
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise YouTubeTokenRefreshError(
                "invalid_response",
                "Google returned an invalid token refresh response.",
            ) from exc

        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise YouTubeTokenRefreshError(
                "invalid_response",
                "Google token refresh response did not include an access token.",
            )

        expires_in_raw = payload.get("expires_in")
        expires_in = int(expires_in_raw) if isinstance(expires_in_raw, (int, float)) and expires_in_raw > 0 else 3600
        current = _parse_utc(now) or datetime.now(timezone.utc)
        expires_at = current + timedelta(seconds=expires_in)

        return {
            "access_token": str(payload["access_token"]),
            "expires_in": expires_in,
            "token_expires_at": expires_at.isoformat(),
            "token_type": str(payload.get("token_type") or "bearer"),
            "scope": str(payload.get("scope") or ""),
        }

    if client is not None:
        return await send(client)
    async with httpx.AsyncClient(timeout=20.0) as http:
        return await send(http)
