from __future__ import annotations

import hashlib
import json
from typing import Any
from datetime import timezone
from urllib.parse import urlsplit

from .studio_models import StudioPostPayload


def _stable_asset_url(value: str | None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    parsed = urlsplit(candidate)
    if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Media URL must be a valid HTTPS URL.")
    hostname = parsed.hostname.lower()
    if hostname.endswith("supabase.co") and "/storage/v1/object/sign/" in parsed.path:
        return None
    return candidate


def canonical_payload_fingerprint(
    payload: StudioPostPayload | dict[str, Any],
    asset_url: str | None = None,
) -> str:
    """Server-side SHA-256 for durable draft/approval revision binding.

    The short JavaScript fingerprint is only a UI stale-response guard. This
    SHA-256 value is the database source of truth.
    """
    model = payload if isinstance(payload, StudioPostPayload) else StudioPostPayload.model_validate(payload)
    canonical_data = model.model_dump(mode="json")
    canonical_data["target_platforms"] = sorted(canonical_data["target_platforms"])
    if model.scheduled_for is not None:
        canonical_data["scheduled_for"] = (
            model.scheduled_for.astimezone(timezone.utc)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )
    stable = {
        "payload": canonical_data,
        "asset_url": _stable_asset_url(asset_url),
    }
    encoded = json.dumps(stable, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
