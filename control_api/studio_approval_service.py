from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .preflight import evaluate_studio_preflight
from .studio_fingerprint import canonical_payload_fingerprint
from .studio_models import PreflightReport, StudioPostPayload


AUTO_APPROVAL_PUBLISH_TARGETS: dict[str, str] = {
    "facebook": "facebook_news_publish",
    "instagram": "instagram_reels_publish",
}


class StudioApprovalRequestError(RuntimeError):
    """Sanitized failure raised when a draft cannot enter the approval queue."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        report: PreflightReport | None = None,
        status_code: int = 422,
    ) -> None:
        self.error_code = error_code
        self.message = message
        self.report = report
        self.status_code = status_code
        super().__init__(error_code)


def can_auto_approve_approval(
    owner_user_id: str,
    target_platforms: Sequence[Any],
    schedules: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True only when every targeted publish schedule allows auto-approval."""
    targets = {
        item.value if hasattr(item, "value") else str(item)
        for item in target_platforms
    }
    if not targets or not targets.issubset(AUTO_APPROVAL_PUBLISH_TARGETS):
        return False

    owner_id = str(owner_user_id)
    selected_schedules = [
        next(
            (
                row for row in schedules
                if isinstance(row, Mapping)
                and str(row.get("owner_user_id") or "") == owner_id
                and row.get("target_key") == AUTO_APPROVAL_PUBLISH_TARGETS.get(platform)
            ),
            None,
        )
        for platform in sorted(targets)
    ]
    auto_modes = {
        row.get("execution_mode")
        for row in selected_schedules
        if isinstance(row, Mapping)
    }
    return (
        len(selected_schedules) == len(targets)
        and all(
            isinstance(row, Mapping)
            and row.get("enabled") is True
            and row.get("approval_mode") == "auto"
            and row.get("require_approval") is True
            for row in selected_schedules
        )
        and len(auto_modes) == 1
        and next(iter(auto_modes), None) in {"dry_run", "live"}
    )


def _resolve_checked_at(repository: Any, checked_at: datetime | None) -> datetime:
    if checked_at is not None:
        return checked_at.astimezone(timezone.utc)
    repo_now = getattr(repository, "_now", None)
    if callable(repo_now):
        current = repo_now()
        if isinstance(current, datetime) and current.tzinfo is not None:
            return current.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def request_draft_approval(
    repository: Any,
    owner_user_id: str,
    draft_id: str,
    payload: StudioPostPayload,
    connections: list[dict[str, Any]],
    *,
    asset_url: str | None = None,
    checked_at: datetime | None = None,
    schedules: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run preflight, create a studio approval, and auto-approve if policy allows."""
    if payload.scheduled_for is None:
        raise StudioApprovalRequestError(
            "approval_schedule_missing",
            "حدد موعداً مستقبلياً قبل طلب الموافقة.",
        )

    now = _resolve_checked_at(repository, checked_at)
    report = evaluate_studio_preflight(payload, connections, now=now)
    if report.overall_status != "ready_for_dry_run":
        raise StudioApprovalRequestError(
            "approval_preflight_blocked",
            "المسودة غير جاهزة للموافقة.",
            report=report,
        )

    report.persistence_mode = "supabase"
    report.payload_fingerprint = canonical_payload_fingerprint(payload, asset_url)
    approval = repository.create_approval(
        owner_user_id, draft_id, payload, report, now, asset_url
    )
    if isinstance(approval, Mapping) and approval.get("status") == "pending":
        schedule_rows = (
            list(schedules)
            if schedules is not None
            else repository.list_schedules(owner_user_id)
        )
        if can_auto_approve_approval(owner_user_id, payload.target_platforms, schedule_rows):
            automatic = repository.auto_approve_studio_approval(
                owner_user_id, str(approval["id"])
            )
            if isinstance(automatic, Mapping) and automatic.get("status") == "approved":
                approval = dict(automatic)

    return {"approval": approval, "preflight": report.model_dump(mode="json")}


def request_generated_drafts_approvals(
    repository: Any,
    owner_user_id: str,
    saved_drafts: Sequence[Mapping[str, Any]],
    *,
    platforms: Sequence[str],
) -> dict[str, Any]:
    """Request approvals for generated drafts without failing generation on error."""
    approvals: list[dict[str, str]] = []
    approval_errors: list[dict[str, str]] = []
    if not saved_drafts:
        return {"approvals": approvals, "approval_errors": approval_errors}

    try:
        connections = repository.list_meta_credentials(owner_user_id, list(platforms))
        if not isinstance(connections, list):
            connections = []
    except Exception:
        for draft in saved_drafts:
            approval_errors.append({
                "draft_id": str(draft.get("id") or ""),
                "error_code": "approval_connections_load_failed",
            })
        return {
            "approvals": approvals,
            "approval_errors": approval_errors,
            "error_code": "approval_connections_load_failed",
        }

    for draft in saved_drafts:
        draft_id = str(draft.get("id") or "")
        try:
            payload = StudioPostPayload.model_validate(draft.get("payload"))
            outcome = request_draft_approval(
                repository,
                owner_user_id,
                draft_id,
                payload,
                connections,
                asset_url=draft.get("asset_url"),
            )
            approval = outcome.get("approval")
            approvals.append({
                "draft_id": draft_id,
                "approval_id": str(approval.get("id") or "") if isinstance(approval, Mapping) else "",
                "status": str(approval.get("status") or "") if isinstance(approval, Mapping) else "",
            })
        except StudioApprovalRequestError as exc:
            approval_errors.append({
                "draft_id": draft_id,
                "error_code": exc.error_code,
            })
        except Exception:
            approval_errors.append({
                "draft_id": draft_id,
                "error_code": "approval_request_failed",
            })

    result: dict[str, Any] = {
        "approvals": approvals,
        "approval_errors": approval_errors,
    }
    if approval_errors:
        result["error_code"] = approval_errors[0]["error_code"]
    return result
