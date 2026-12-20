from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from control_api.token_vault import TokenVault


def check_environment(environ: Mapping[str, Any] | None = None) -> dict[str, object]:
    """Validate required runtime configuration without network access or secret disclosure."""
    env = os.environ if environ is None else environ

    supabase_url = str(env.get("SUPABASE_URL") or "").strip()
    try:
        parsed_url = urlsplit(supabase_url)
        # Accessing .port also validates malformed port syntax.
        _ = parsed_url.port
        supabase_url_valid = (
            parsed_url.scheme.lower() == "https"
            and bool(parsed_url.hostname)
            and not parsed_url.username
            and not parsed_url.password
            and not parsed_url.fragment
        )
    except (TypeError, ValueError):
        supabase_url_valid = False

    service_role_key_present = bool(
        str(env.get("SUPABASE_SERVICE_ROLE_KEY") or env.get("SUPABASE_SERVICE_KEY") or "").strip()
    )

    token_key = str(env.get("TOKEN_ENCRYPTION_KEY") or "").strip()
    try:
        if not token_key:
            raise RuntimeError
        TokenVault(keys=[token_key])
        token_key_valid = True
    except Exception:
        token_key_valid = False

    gemini_key_present = bool(str(env.get("GEMINI_API_KEY") or "").strip())

    raw_owners = str(env.get("HT_STUDIO_ALLOWED_USER_IDS") or "")
    owner_entries = [item.strip() for item in raw_owners.split(",") if item.strip()]
    owner_allowlist_valid = False
    if len(owner_entries) == 1:
        try:
            UUID(owner_entries[0])
            owner_allowlist_valid = True
        except (TypeError, ValueError, AttributeError):
            owner_allowlist_valid = False

    video_engine = str(env.get("VIDEO_ENGINE") or "").strip().lower()
    video_engine_allowed = not video_engine or video_engine == "wikimedia"

    checks = {
        "supabase_url_https": supabase_url_valid,
        "supabase_service_role_key_present": service_role_key_present,
        "token_encryption_key_valid": token_key_valid,
        "gemini_api_key_present": gemini_key_present,
        "owner_allowlist_single_valid_uuid": owner_allowlist_valid,
        "video_engine_allowed": video_engine_allowed,
    }
    error_map = {
        "supabase_url_https": "supabase_url_must_be_https",
        "supabase_service_role_key_present": "supabase_service_role_key_missing",
        "token_encryption_key_valid": "token_encryption_key_invalid",
        "gemini_api_key_present": "gemini_api_key_missing",
        "owner_allowlist_single_valid_uuid": "owner_allowlist_must_contain_one_valid_uuid",
        "video_engine_allowed": "video_engine_not_allowed",
    }
    errors = [error_map[name] for name, passed in checks.items() if not passed]
    return {
        "ok": not errors,
        "checks": checks,
        "error_codes": errors,
    }


def main() -> int:
    result = check_environment()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
