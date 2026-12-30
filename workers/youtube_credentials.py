"""Owner-scoped YouTube credentials for the scheduled worker.

Uses the same encrypted platform_connections rows and refresh helpers as Publish Now.
This module is deliberately separate from MetaCredential loading.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID

from control_api.oauth_providers import load_provider_config
from control_api.token_vault import TokenVault
from control_api.youtube_auth import (
    YouTubeTokenRefreshError,
    is_token_expiring,
    refresh_youtube_access_token,
)

YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"


class YouTubeCredentialError(RuntimeError):
    def __init__(self, error_code: str, *, retryable: bool = False) -> None:
        self.error_code = error_code if error_code.replace("_", "").isalnum() else "youtube_credential_error"
        self.retryable = retryable
        super().__init__(self.error_code)


@dataclass(frozen=True, slots=True)
class YouTubeCredential:
    external_account_id: str
    account_name: str
    access_token: str = field(repr=False)

    def __repr__(self) -> str:
        return f"<YouTubeCredential account={self.account_name!r} token=[REDACTED]>"


def load_youtube_credential(
    repository: Any,
    owner_user_id: str,
    *,
    expected_channel_id: str | None = None,
    allowed_owner_ids: Sequence[str] | None = None,
    vault: TokenVault | None = None,
    now: datetime | None = None,
) -> YouTubeCredential:
    try:
        owner = str(UUID(str(owner_user_id)))
        allowed = {str(UUID(str(item))) for item in (allowed_owner_ids or ())}
    except (TypeError, ValueError, AttributeError):
        raise YouTubeCredentialError("invalid_owner_id") from None
    if not allowed or owner not in allowed:
        raise YouTubeCredentialError("owner_not_allowed")
    target_channel_id = str(expected_channel_id or "").strip()
    if not target_channel_id:
        raise YouTubeCredentialError("youtube_channel_id_required")
    try:
        rows = repository.get_youtube_credentials(owner)
    except Exception:
        raise YouTubeCredentialError("credential_repository_error", retryable=True) from None
    if not isinstance(rows, list) or not rows:
        raise YouTubeCredentialError("youtube_connection_unavailable")
    matched = [
        item for item in rows
        if isinstance(item, dict)
        and item.get("connection_status") == "connected"
        and str(item.get("external_account_id") or "").strip() == target_channel_id
    ]
    if not matched:
        raise YouTubeCredentialError("youtube_channel_mismatch")
    if len(matched) > 1:
        raise YouTubeCredentialError("youtube_channel_ambiguous")
    row = matched[0]
    account_id = str(row.get("external_account_id") or "").strip()
    account_name = str(row.get("account_name") or "").strip()
    if not account_id or not row.get("id") or not account_name:
        raise YouTubeCredentialError("youtube_channel_identity_unverified")
    scopes = row.get("granted_scopes")
    if not isinstance(scopes, (list, tuple, set)) or YOUTUBE_UPLOAD_SCOPE not in scopes:
        raise YouTubeCredentialError("youtube_upload_scope_missing")
    try:
        token_vault = vault or TokenVault()
        access_token = token_vault.decrypt(str(row.get("access_token_ciphertext") or ""))
    except Exception:
        raise YouTubeCredentialError("youtube_token_decryption_failed") from None
    if not access_token:
        raise YouTubeCredentialError("youtube_access_token_missing")

    if is_token_expiring(row.get("token_expires_at"), now=now):
        try:
            refresh_cipher = row.get("refresh_token_ciphertext")
            if not isinstance(refresh_cipher, str) or not refresh_cipher:
                raise YouTubeTokenRefreshError("missing_refresh_token", "Refresh token unavailable.")
            refreshed = asyncio.run(refresh_youtube_access_token(
                load_provider_config("youtube"),
                refresh_token=token_vault.decrypt(refresh_cipher),
                now=now,
            ))
            access_token = str(refreshed["access_token"])
            persisted = repository.update_youtube_credentials(
                owner,
                str(row["id"]),
                access_token_ciphertext=token_vault.encrypt(access_token),
                token_expires_at=str(refreshed["token_expires_at"]),
            )
            if persisted is not True:
                raise YouTubeCredentialError("youtube_token_persist_failed", retryable=True)
        except YouTubeTokenRefreshError as error:
            raise YouTubeCredentialError(error.error_code, retryable=error.retryable) from None
        except YouTubeCredentialError:
            raise
        except Exception:
            raise YouTubeCredentialError("youtube_token_refresh_failed", retryable=True) from None

    return YouTubeCredential(
        external_account_id=account_id,
        account_name=account_name,
        access_token=access_token,
    )
