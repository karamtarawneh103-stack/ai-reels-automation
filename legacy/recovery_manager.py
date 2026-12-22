import os
import logging
from enum import Enum
from dataclasses import dataclass
from datetime import datetime, timezone

import requests
from cryptography.fernet import Fernet, InvalidToken
from supabase import Client


logger = logging.getLogger("recovery_manager")

GRAPH_API_VERSION = "v22.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
DEBUG_ENDPOINT = f"{GRAPH_BASE}/debug_token"


class TokenStatus(Enum):
    VALID = "VALID"
    INVALID = "INVALID"
    UNKNOWN = "UNKNOWN"
    PERMISSIONS_MISSING = "PERMISSIONS_MISSING"


@dataclass
class TokenVerification:
    status: TokenStatus
    expires_at: datetime | None = None
    expiry_known: bool = False


class InstagramTokenManager:
    def __init__(self, supabase: Client):
        self.supabase = supabase

        self.ig_user_id = os.environ["IG_USER_ID"].strip()
        self.initial_token = os.environ.get("IG_INITIAL_TOKEN", "").strip()

        self.app_id = os.environ.get("INSTAGRAM_APP_ID", "").strip()
        self.app_secret = os.environ.get("INSTAGRAM_APP_SECRET", "").strip()

        encryption_key = os.environ.get("TOKEN_ENCRYPTION_KEY", "").strip()

        if not self.ig_user_id:
            raise RuntimeError("IG_USER_ID is empty.")

        if not encryption_key:
            raise RuntimeError("TOKEN_ENCRYPTION_KEY is missing.")

        try:
            self.fernet = Fernet(encryption_key.encode("utf-8"))
        except (ValueError, TypeError) as exc:
            raise RuntimeError(
                "TOKEN_ENCRYPTION_KEY is invalid. "
                "It must be a valid Fernet key."
            ) from exc

    # ---------------------------------------------------------
    # Encryption
    # ---------------------------------------------------------

    def _encrypt_token(self, token: str) -> str:
        return self.fernet.encrypt(
            token.encode("utf-8")
        ).decode("utf-8")

    def _decrypt_token(self, encrypted_token: str) -> str:
        try:
            return self.fernet.decrypt(
                encrypted_token.encode("utf-8")
            ).decode("utf-8")

        except (InvalidToken, ValueError, TypeError) as exc:
            raise RuntimeError(
                "Cannot decrypt stored Instagram token. "
                "Check TOKEN_ENCRYPTION_KEY."
            ) from exc

    # ---------------------------------------------------------
    # Date handling
    # ---------------------------------------------------------

    @staticmethod
    def _parse_iso_datetime(value: str | None) -> datetime | None:
        if not value:
            return None

        try:
            dt = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            )

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

            return dt.astimezone(timezone.utc)

        except (ValueError, TypeError) as exc:
            raise RuntimeError(
                "Stored token expiration date has an invalid format."
            ) from exc

    # ---------------------------------------------------------
    # Verify access to the configured Instagram account
    # ---------------------------------------------------------

    def _check_ig_account(self, token: str) -> TokenStatus:
        endpoint = f"{GRAPH_BASE}/{self.ig_user_id}"

        try:
            resp = requests.get(
                endpoint,
                params={"fields": "id,username"},
                headers={
                    "Authorization": f"Bearer {token}",
                },
                timeout=20,
            )

        except requests.RequestException as exc:
            logger.warning(
                "Instagram account verification failed temporarily: %s",
                type(exc).__name__,
            )
            return TokenStatus.UNKNOWN

        if resp.status_code == 200:
            try:
                data = resp.json()
            except ValueError:
                return TokenStatus.UNKNOWN

            returned_id = str(data.get("id", ""))

            if returned_id == self.ig_user_id:
                return TokenStatus.VALID

            logger.warning(
                "Meta returned an unexpected Instagram account ID."
            )
            return TokenStatus.UNKNOWN

        if resp.status_code in (400, 401, 403):
            try:
                error = resp.json().get("error") or {}
                error_code = error.get("code")
            except (ValueError, AttributeError):
                error_code = None

            if error_code == 190:
                logger.warning(
                    "Meta rejected the Instagram token (OAuth error 190)."
                )
                return TokenStatus.INVALID

        logger.warning(
            "Instagram account verification returned HTTP %s.",
            resp.status_code,
        )

        return TokenStatus.UNKNOWN

    # ---------------------------------------------------------
    # Verify token metadata through Meta debug_token
    # ---------------------------------------------------------

    def _debug_token(self, token: str) -> TokenVerification | None:
        if not self.app_id or not self.app_secret:
            logger.info(
                "Meta debug_token verification is unavailable; "
                "app credentials are not configured."
            )
            return None

        app_token = f"{self.app_id}|{self.app_secret}"

        try:
            resp = requests.get(
                DEBUG_ENDPOINT,
                params={
                    "input_token": token,
                },
                headers={
                    "Authorization": f"Bearer {app_token}",
                },
                timeout=20,
            )

        except requests.RequestException as exc:
            logger.warning(
                "Meta debug_token request failed: %s",
                type(exc).__name__,
            )
            return TokenVerification(
                status=TokenStatus.UNKNOWN,
                expiry_known=False,
            )

        if resp.status_code != 200:
            logger.warning(
                "Meta debug_token returned HTTP %s.",
                resp.status_code,
            )
            return TokenVerification(
                status=TokenStatus.UNKNOWN,
                expiry_known=False,
            )

        try:
            response_data = resp.json()
            payload = response_data.get("data") or {}

        except (ValueError, AttributeError):
            return TokenVerification(
                status=TokenStatus.UNKNOWN,
                expiry_known=False,
            )

        is_valid = payload.get("is_valid")

        if is_valid is False:
            logger.warning(
                "Meta debug_token reports that the token is invalid."
            )
            return TokenVerification(
                status=TokenStatus.INVALID,
                expiry_known=False,
            )

        if is_valid is not True:
            return TokenVerification(
                status=TokenStatus.UNKNOWN,
                expiry_known=False,
            )

        raw_expiry = payload.get("expires_at")

        if isinstance(raw_expiry, (int, float)) and raw_expiry > 0:
            try:
                expiry = datetime.fromtimestamp(
                    raw_expiry,
                    tz=timezone.utc,
                )
            except (ValueError, OverflowError, OSError):
                return TokenVerification(
                    status=TokenStatus.UNKNOWN,
                    expiry_known=False,
                )

            return TokenVerification(
                status=TokenStatus.VALID,
                expires_at=expiry,
                expiry_known=True,
            )

        # Meta confirmed the token is valid but did not provide
        # a fixed expiration timestamp.
        return TokenVerification(
            status=TokenStatus.VALID,
            expires_at=None,
            expiry_known=True,
        )

    # ---------------------------------------------------------
    # Verify the minimum permissions required for publishing Reels
    # ---------------------------------------------------------

    def _check_required_permissions(self, token: str) -> TokenStatus:
        required = {"instagram_basic", "instagram_content_publish"}
        try:
            resp = requests.get(
                f"{GRAPH_BASE}/me/permissions",
                headers={"Authorization": f"Bearer {token}"},
                timeout=20,
            )
        except requests.RequestException as exc:
            logger.warning(
                "Instagram permission verification failed temporarily: %s",
                type(exc).__name__,
            )
            return TokenStatus.UNKNOWN

        if not resp.ok:
            logger.warning(
                "Instagram permission verification returned HTTP %s.",
                resp.status_code,
            )
            return TokenStatus.UNKNOWN

        try:
            entries = resp.json().get("data") or []
        except (ValueError, AttributeError):
            return TokenStatus.UNKNOWN

        granted = {
            entry.get("permission")
            for entry in entries
            if isinstance(entry, dict) and entry.get("status") == "granted"
        }
        missing = sorted(required - granted)
        if missing:
            logger.error(
                "Instagram token is missing required publishing permissions: %s",
                ", ".join(missing),
            )
            return TokenStatus.PERMISSIONS_MISSING

        return TokenStatus.VALID

    # ---------------------------------------------------------
    # Combined verification
    # ---------------------------------------------------------

    def verify_token(self, token: str) -> TokenVerification:
        cleaned = (token or "").strip()

        if not cleaned:
            return TokenVerification(
                status=TokenStatus.INVALID,
                expiry_known=False,
            )

        account_status = self._check_ig_account(cleaned)

        if account_status in (TokenStatus.INVALID, TokenStatus.UNKNOWN):
            return TokenVerification(
                status=account_status,
                expiry_known=False,
            )

        permission_status = self._check_required_permissions(cleaned)
        if permission_status != TokenStatus.VALID:
            return TokenVerification(
                status=permission_status,
                expiry_known=False,
            )

        debug_result = self._debug_token(cleaned)

        if debug_result is not None:

            if debug_result.status == TokenStatus.INVALID:
                return TokenVerification(
                    status=TokenStatus.INVALID,
                    expiry_known=False,
                )

            if debug_result.status == TokenStatus.UNKNOWN:
                return TokenVerification(
                    status=TokenStatus.UNKNOWN,
                    expiry_known=False,
                )

            if account_status != TokenStatus.VALID:
                return TokenVerification(
                    status=TokenStatus.UNKNOWN,
                    expiry_known=False,
                )

            return debug_result

        # Without app credentials, successful access to the
        # configured Instagram account is the available check.
        if account_status == TokenStatus.VALID:
            return TokenVerification(
                status=TokenStatus.VALID,
                expiry_known=False,
            )

        return TokenVerification(
            status=TokenStatus.UNKNOWN,
            expiry_known=False,
        )

    # ---------------------------------------------------------
    # Save credentials
    # ---------------------------------------------------------

    def _save_credentials(
        self,
        token: str,
        expires_at: datetime | None,
        clear_legacy: bool = False,
        refresh_timestamp: bool = True,
    ) -> None:

        now_iso = datetime.now(timezone.utc).isoformat()

        payload: dict[str, object] = {
            "id": "primary",
            "ig_user_id": self.ig_user_id,
            "encrypted_access_token": self._encrypt_token(token),
            "token_expires_at": (
                expires_at.isoformat()
                if expires_at is not None
                else None
            ),
            "updated_at": now_iso,
        }

        if refresh_timestamp:
            payload["last_refreshed_at"] = now_iso

        if clear_legacy:
            payload["access_token"] = None
            payload["expires_at"] = None

        self.supabase.table(
            "instagram_credentials"
        ).upsert(
            payload,
            on_conflict="ig_user_id",
        ).execute()

        logger.info(
            "Encrypted Instagram credentials saved for ig_user_id=%s.",
            self.ig_user_id,
        )

    # ---------------------------------------------------------
    # Get a verified token
    # ---------------------------------------------------------

    def get_valid_token(self) -> str:

        result = (
            self.supabase.table("instagram_credentials")
            .select(
                "id, ig_user_id, encrypted_access_token, "
                "token_expires_at, access_token, expires_at"
            )
            .eq("ig_user_id", self.ig_user_id)
            .limit(1)
            .execute()
        )

        rows = result.data or []

        now = datetime.now(timezone.utc)

        # -----------------------------------------------------
        # No stored credentials: verify initial token first
        # -----------------------------------------------------

        if not rows:

            if not self.initial_token:
                raise RuntimeError(
                    "No stored Instagram credentials and "
                    "IG_INITIAL_TOKEN is empty."
                )

            verification = self.verify_token(self.initial_token)

            if verification.status == TokenStatus.INVALID:
                raise RuntimeError(
                    "IG_INITIAL_TOKEN is INVALID at Meta."
                )

            if verification.status == TokenStatus.UNKNOWN:
                raise RuntimeError(
                    "IG_INITIAL_TOKEN verification is UNKNOWN. "
                    "Pipeline stopped safely; no credentials were saved."
                )

            if verification.status == TokenStatus.PERMISSIONS_MISSING:
                raise RuntimeError(
                    "IG_INITIAL_TOKEN lacks instagram_basic and/or "
                    "instagram_content_publish. Grant the required Meta "
                    "permissions and provide a newly authorized token."
                )

            expiry = (
                verification.expires_at
                if verification.expiry_known
                else None
            )

            self._save_credentials(
                token=self.initial_token,
                expires_at=expiry,
                clear_legacy=True,
                refresh_timestamp=True,
            )

            return self.initial_token

        # -----------------------------------------------------
        # Read stored credentials
        # -----------------------------------------------------

        record = rows[0]

        encrypted_token = (
            record.get("encrypted_access_token") or ""
        ).strip()

        legacy_token = (
            record.get("access_token") or ""
        ).strip()

        migrated_legacy = False

        if encrypted_token:
            token = self._decrypt_token(encrypted_token)

            stored_expiry = self._parse_iso_datetime(
                record.get("token_expires_at")
            )

        elif legacy_token:
            logger.info(
                "Legacy plaintext token found. "
                "Migration will occur only after successful verification."
            )

            token = legacy_token
            migrated_legacy = True

            stored_expiry = self._parse_iso_datetime(
                record.get("token_expires_at")
                or record.get("expires_at")
            )

        else:
            raise RuntimeError(
                "No usable token found in instagram_credentials."
            )

        # -----------------------------------------------------
        # Verify stored token before making any changes
        # -----------------------------------------------------

        verification = self.verify_token(token)

        if verification.status == TokenStatus.UNKNOWN:
            raise RuntimeError(
                "Meta verification is UNKNOWN. "
                "Pipeline stopped safely. "
                "Stored credentials were not modified."
            )

        if verification.status == TokenStatus.PERMISSIONS_MISSING:
            if self.initial_token and self.initial_token != token:
                replacement = self.verify_token(self.initial_token)

                if replacement.status == TokenStatus.UNKNOWN:
                    raise RuntimeError(
                        "Stored token lacks publishing permissions, but "
                        "IG_INITIAL_TOKEN could not be verified. "
                        "Stored credentials were not modified."
                    )

                if replacement.status == TokenStatus.PERMISSIONS_MISSING:
                    raise RuntimeError(
                        "Both the stored token and IG_INITIAL_TOKEN lack "
                        "instagram_basic and/or instagram_content_publish."
                    )

                if replacement.status == TokenStatus.INVALID:
                    raise RuntimeError(
                        "Stored token lacks publishing permissions and "
                        "IG_INITIAL_TOKEN is invalid at Meta."
                    )

                self._save_credentials(
                    token=self.initial_token,
                    expires_at=(
                        replacement.expires_at
                        if replacement.expiry_known
                        else None
                    ),
                    clear_legacy=True,
                    refresh_timestamp=True,
                )
                logger.info(
                    "Stored token lacked publishing permissions. "
                    "Replaced it with a verified, authorized IG_INITIAL_TOKEN."
                )
                return self.initial_token

            raise RuntimeError(
                "Stored Instagram token lacks instagram_basic and/or "
                "instagram_content_publish. Re-authorize the Meta app, "
                "update IG_INITIAL_TOKEN, and retry."
            )

        # -----------------------------------------------------
        # Stored token is invalid: try initial replacement
        # -----------------------------------------------------

        if verification.status == TokenStatus.INVALID:

            if self.initial_token and self.initial_token != token:

                replacement = self.verify_token(
                    self.initial_token
                )

                if replacement.status == TokenStatus.UNKNOWN:
                    raise RuntimeError(
                        "Stored token is INVALID, but verification of "
                        "IG_INITIAL_TOKEN is UNKNOWN. "
                        "No credentials were modified."
                    )

                if replacement.status == TokenStatus.INVALID:
                    raise RuntimeError(
                        "Both stored token and IG_INITIAL_TOKEN "
                        "are INVALID at Meta."
                    )

                if replacement.status == TokenStatus.PERMISSIONS_MISSING:
                    raise RuntimeError(
                        "IG_INITIAL_TOKEN lacks instagram_basic and/or "
                        "instagram_content_publish. No credentials were modified."
                    )

                logger.info(
                    "Stored token is invalid. "
                    "Switching to verified IG_INITIAL_TOKEN."
                )

                new_expiry = (
                    replacement.expires_at
                    if replacement.expiry_known
                    else None
                )

                self._save_credentials(
                    token=self.initial_token,
                    expires_at=new_expiry,
                    clear_legacy=True,
                    refresh_timestamp=True,
                )

                return self.initial_token

            raise RuntimeError(
                "Stored Instagram token is INVALID at Meta "
                "and no different replacement token is available."
            )

        # -----------------------------------------------------
        # Token is valid: determine the authoritative expiry
        # -----------------------------------------------------

        if verification.expiry_known:
            final_expiry = verification.expires_at
        else:
            final_expiry = stored_expiry

        # Meta confirmed validity, but the only available
        # expiration date is an old stored date.
        if final_expiry is not None and final_expiry <= now:
            raise RuntimeError(
                "Token is currently accessible, but its stored "
                "expiration date is in the past and Meta did not "
                "provide a new authoritative expiration date. "
                "Manual review is required."
            )

        expiry_changed = (
            verification.expiry_known
            and verification.expires_at != stored_expiry
        )

        # -----------------------------------------------------
        # Migrate or update only after successful verification
        # -----------------------------------------------------

        if migrated_legacy or expiry_changed:

            self._save_credentials(
                token=token,
                expires_at=final_expiry,
                clear_legacy=True,
                refresh_timestamp=expiry_changed,
            )

        logger.info(
            "Instagram token verified successfully. "
            "Expiration known: %s.",
            final_expiry is not None,
        )

        return token
