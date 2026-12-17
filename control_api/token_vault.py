"""Server-side Fernet token encryption for platform OAuth credentials.

The primary key is TOKEN_ENCRYPTION_KEY. During key rotation, provide old
Fernet keys in TOKEN_ENCRYPTION_FALLBACK_KEYS as a comma-separated list.
Never put either setting in source control or expose it to a browser.
"""
from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class TokenVault:
    """Encrypt/decrypt OAuth tokens without logging or exposing key material."""

    def __init__(self, keys: list[str] | None = None) -> None:
        configured = keys
        if configured is None:
            primary = os.getenv("TOKEN_ENCRYPTION_KEY", "").strip()
            fallbacks = os.getenv("TOKEN_ENCRYPTION_FALLBACK_KEYS", "")
            configured = ([primary] if primary else []) + [
                item.strip() for item in fallbacks.split(",") if item.strip()
            ]

        if not configured:
            raise RuntimeError("Token encryption is not configured.")

        try:
            self._fernet = MultiFernet(
                [Fernet(key.encode("utf-8")) for key in configured]
            )
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Token encryption configuration is invalid.") from exc

    def encrypt(self, token: str) -> str:
        if not isinstance(token, str) or not token:
            raise ValueError("A non-empty token is required.")
        return self._fernet.encrypt(token.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if not isinstance(ciphertext, str) or not ciphertext:
            raise ValueError("A non-empty encrypted token is required.")
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError, ValueError) as exc:
            raise ValueError(
                "Token decryption failed; verify the configured encryption keys."
            ) from exc

    def rotate(self, ciphertext: str) -> str:
        """Re-encrypt with the primary key while accepting configured fallbacks."""
        if not isinstance(ciphertext, str) or not ciphertext:
            raise ValueError("A non-empty encrypted token is required.")
        try:
            return self._fernet.rotate(ciphertext.encode("ascii")).decode("ascii")
        except (InvalidToken, UnicodeError, ValueError) as exc:
            raise ValueError(
                "Token rotation failed; verify the configured encryption keys."
            ) from exc
