from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Mapping, Protocol, Sequence
from uuid import UUID

from control_api.token_vault import TokenVault


SUPPORTED_PLATFORMS = frozenset({"facebook", "instagram"})
REQUIRED_PUBLISH_SCOPES = {
    "facebook": frozenset({"pages_manage_posts", "pages_manage_engagement"}),
    "instagram": frozenset({"instagram_basic", "instagram_content_publish"}),
}
_ERROR_CODE = re.compile(r"^[a-z0-9_.:-]{1,64}$")


class CredentialRepository(Protocol):
    def list_meta_credentials(
        self, owner_user_id: str, platforms: Sequence[str]
    ) -> list[dict[str, object]]: ...


class MetaCredentialError(RuntimeError):
    """A sanitized credential error; never carries tokens or ciphertext."""

    def __init__(self, error_code: str, platform: str | None = None) -> None:
        safe_code = error_code if _ERROR_CODE.fullmatch(error_code or "") else "credential_error"
        self.error_code = safe_code
        self.platform = platform if platform in SUPPORTED_PLATFORMS else None
        label = f" for {self.platform}" if self.platform else ""
        super().__init__(f"{safe_code}{label}")


@dataclass(frozen=True, slots=True)
class MetaCredential:
    platform: str
    external_account_id: str
    account_name: str
    access_token: str = field(repr=False)
    granted_scopes: frozenset[str] = field(default_factory=frozenset, repr=False)

    def __repr__(self) -> str:
        return (
            f"<MetaCredential platform={self.platform!r} "
            f"account={self.account_name!r} token=[REDACTED]>"
        )

    __str__ = __repr__

    def to_safe_dict(self) -> dict[str, object]:
        return {
            "platform": self.platform,
            "external_account_id": self.external_account_id,
            "account_name": self.account_name,
            "granted_scopes": sorted(self.granted_scopes),
            "access_token": "[REDACTED]",
        }


def _owner_uuid(
    owner_user_id: str, allowed_owner_ids: Sequence[str] | None = None
) -> str:
    try:
        normalized = str(UUID(str(owner_user_id)))
    except (ValueError, TypeError, AttributeError):
        raise MetaCredentialError("invalid_owner_id") from None
    raw = os.getenv("HT_STUDIO_ALLOWED_USER_IDS", "") if allowed_owner_ids is None else None
    entries = (
        [item.strip() for item in raw.split(",") if item.strip()]
        if raw is not None
        else list(allowed_owner_ids or ())
    )
    if not entries:
        raise MetaCredentialError("owner_allowlist_missing")
    try:
        allowed = {str(UUID(item)) for item in entries}
    except (ValueError, TypeError, AttributeError):
        raise MetaCredentialError("owner_allowlist_invalid") from None
    if normalized not in allowed:
        raise MetaCredentialError("owner_not_allowed")
    return normalized


def _expiry_is_past(
    value: object, now: datetime, *, safety_buffer: timedelta = timedelta(seconds=60)
) -> bool:
    if value in (None, ""):
        return False
    if not isinstance(value, str):
        raise MetaCredentialError("invalid_token_expiry")
    try:
        expiry = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise MetaCredentialError("invalid_token_expiry") from None
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return expiry.astimezone(timezone.utc) <= (
        now.astimezone(timezone.utc) + safety_buffer
    )


def load_meta_credentials(
    repository: CredentialRepository,
    owner_user_id: str,
    *,
    vault: TokenVault | None = None,
    platforms: Sequence[str] = ("facebook", "instagram"),
    required_platforms: Sequence[str] | None = None,
    expected_account_ids: Mapping[str, str] | None = None,
    allowed_owner_ids: Sequence[str] | None = None,
    now: datetime | None = None,
) -> dict[str, MetaCredential]:
    """Load only connected Facebook/Instagram credentials into memory.

    Database access is delegated to the repository. The function never returns
    ciphertext, never logs token material, and fails closed on scope or owner
    mismatches. YouTube is deliberately unsupported in Wave 3.
    """
    owner_id = _owner_uuid(owner_user_id, allowed_owner_ids)
    requested = tuple(dict.fromkeys(str(item).strip().lower() for item in platforms))
    if not requested or any(item not in SUPPORTED_PLATFORMS for item in requested):
        raise MetaCredentialError("unsupported_platform")
    required = set(required_platforms if required_platforms is not None else requested)
    if not required.issubset(set(requested)):
        raise MetaCredentialError("invalid_required_platforms")

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise MetaCredentialError("invalid_clock")
    try:
        rows = repository.list_meta_credentials(owner_id, requested)
    except Exception:
        raise MetaCredentialError("credential_repository_error") from None
    if not isinstance(rows, list):
        raise MetaCredentialError("credential_repository_error")

    try:
        token_vault = vault or TokenVault()
    except Exception:
        raise MetaCredentialError("token_vault_unavailable") from None

    normalized_expected: dict[str, str] = {}
    for plat, acct in (expected_account_ids or {}).items():
        p_key = str(plat or "").strip().lower()
        a_val = str(acct or "").strip()
        if p_key in SUPPORTED_PLATFORMS and a_val:
            normalized_expected[p_key] = a_val

    credentials: dict[str, MetaCredential] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        platform = str(row.get("platform") or "").strip().lower()
        if platform not in requested or platform not in SUPPORTED_PLATFORMS:
            continue
        if row.get("connection_status") != "connected":
            continue

        account_id = str(row.get("external_account_id") or "").strip()
        if not account_id:
            continue
        expected_id = normalized_expected.get(platform)
        if expected_id and account_id != expected_id:
            continue
        if platform in credentials:
            raise MetaCredentialError("ambiguous_connection", platform)

        if _expiry_is_past(row.get("token_expires_at"), current):
            raise MetaCredentialError("token_expired", platform)

        scopes_value = row.get("granted_scopes")
        scopes = frozenset(
            item for item in scopes_value
            if isinstance(item, str) and item
        ) if isinstance(scopes_value, (list, tuple, set)) else frozenset()
        missing = REQUIRED_PUBLISH_SCOPES[platform] - scopes
        if missing:
            raise MetaCredentialError("missing_publish_permission", platform)

        ciphertext = row.get("access_token_ciphertext")
        if not isinstance(ciphertext, str) or not ciphertext:
            raise MetaCredentialError("missing_access_token", platform)
        try:
            access_token = token_vault.decrypt(ciphertext)
        except Exception:
            raise MetaCredentialError("token_decryption_failed", platform) from None
        if not isinstance(access_token, str) or not access_token:
            raise MetaCredentialError("invalid_access_token", platform)

        credentials[platform] = MetaCredential(
            platform=platform,
            external_account_id=account_id,
            account_name=str(row.get("account_name") or account_id),
            access_token=access_token,
            granted_scopes=scopes,
        )

    missing_platforms = required - set(credentials)
    if missing_platforms:
        platform = sorted(missing_platforms)[0]
        if platform in normalized_expected:
            code = "facebook_page_mismatch" if platform == "facebook" else "instagram_account_mismatch"
            raise MetaCredentialError(code, platform)
        raise MetaCredentialError("connected_account_unavailable", platform)
    return credentials
