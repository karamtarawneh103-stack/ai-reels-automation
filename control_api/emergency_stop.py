"""Owner-only centralized emergency stop for HT STUDIO automation schedules."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID


class EmergencyStopError(PermissionError):
    """Raised when an unauthorized caller attempts to trigger the emergency stop."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def _allowed_owners(allowed_owner_ids: Sequence[str] | None) -> set[str]:
    if allowed_owner_ids is not None:
        return {str(item).strip() for item in allowed_owner_ids if str(item).strip()}
    raw = os.getenv("HT_STUDIO_ALLOWED_USER_IDS", "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def pause_all_schedules(
    repository: Any,
    owner_user_id: str,
    *,
    allowed_owner_ids: Sequence[str] | None = None,
    reason: str = "owner_emergency_stop",
) -> dict[str, Any]:
    """Disable every enabled automation schedule for the verified owner.

    Never deletes drafts, media assets, or published posts.
    """
    try:
        owner = str(UUID(str(owner_user_id)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise EmergencyStopError("invalid_owner_id", "Owner ID is invalid.") from exc

    allowed = _allowed_owners(allowed_owner_ids)
    if not allowed or owner not in allowed:
        raise EmergencyStopError("owner_not_allowed", "Caller is not authorized to trigger emergency stop.")

    schedules = list(repository.list_schedules(owner) or [])
    disabled_targets: list[str] = []
    already_disabled = 0
    now_iso = datetime.now(timezone.utc).isoformat()

    for row in schedules:
        target_key = str(row.get("target_key") or "")
        if not target_key:
            continue
        if row.get("enabled") is not True:
            already_disabled += 1
            continue
        repository.save_schedule(
            {
                "p_owner_user_id": owner,
                "p_target_key": target_key,
                "p_enabled": False,
                "p_execution_mode": str(row.get("execution_mode") or "dry_run"),
                "p_approval_mode": str(row.get("approval_mode") or "manual"),
                "p_require_approval": True,
                "p_timezone": str(row.get("timezone") or "Asia/Amman"),
                "p_schedule_slots": list(row.get("schedule_slots") or []),
                "p_next_run_at": None,
            }
        )
        disabled_targets.append(target_key)

    return {
        "status": "paused",
        "owner_user_id": owner,
        "reason": reason[:120],
        "triggered_at": now_iso,
        "disabled_count": len(disabled_targets),
        "disabled_targets": disabled_targets,
        "already_disabled": already_disabled,
        "total_schedules": len(schedules),
    }
