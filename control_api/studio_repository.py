from __future__ import annotations

import hashlib
from copy import deepcopy
import re
from datetime import date, datetime, time, timezone, timedelta
from threading import RLock
from uuid import UUID, uuid4
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from supabase import Client

from .studio_fingerprint import canonical_payload_fingerprint
from .studio_models import PreflightReport, StudioPostPayload


class StudioRepository(Protocol):
    def list_drafts(self, owner_user_id: str) -> list[dict[str, Any]]: ...
    def list_content_history(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]: ...
    def save_draft(self, owner_user_id: str, draft: dict[str, Any]) -> dict[str, Any]: ...
    def archive_draft(self, owner_user_id: str, draft_id: str) -> bool: ...
    def list_approvals(self, owner_user_id: str, draft_id: str | None = None) -> list[dict[str, Any]]: ...
    def get_approval(self, owner_user_id: str, approval_id: str) -> dict[str, Any] | None: ...

    def create_approval(
        self, owner_user_id: str, draft_id: str, payload: StudioPostPayload,
        report: PreflightReport, checked_at: datetime, asset_url: str | None = None,
    ) -> dict[str, Any]: ...
    def decide_approval(
        self, owner_user_id: str, approval_id: str, decision: str,
        checked_at: datetime | None, decision_note: str | None = None,
    ) -> dict[str, Any]: ...
    def complete_dry_run(self, owner_user_id: str, approval_id: str, simulation_id: str) -> dict[str, Any]: ...
    def list_events(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]: ...
    def list_schedules(self, owner_user_id: str) -> list[dict[str, Any]]: ...
    def list_publish_jobs(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]: ...
    def save_schedule(self, args: dict[str, Any]) -> dict[str, Any]: ...
    def list_meta_credentials(self, owner_user_id: str, platforms: list[str] | tuple[str, ...]) -> list[dict[str, Any]]: ...
    def get_meta_credentials(self, owner_user_id: str, platforms: list[str] | tuple[str, ...]) -> list[dict[str, Any]]: ...
    def enqueue_scheduled_job(self, schedule_id: str, run_date: date | str, local_time: str, scheduled_for: datetime | str) -> dict[str, Any]: ...
    def claim_publish_job(self, owner_user_id: str, job_id: str) -> dict[str, Any] | None: ...
    def mark_publish_job_started(self, owner_user_id: str, job_id: str, fencing_token: int) -> bool: ...
    def finish_publish_job(self, owner_user_id: str, job_id: str, fencing_token: int, result_status: str, *, error_code: str | None = None) -> bool: ...
    def reconcile_stale_publish_jobs(self, owner_user_id: str) -> int: ...


def _rpc_data(result: Any) -> dict[str, Any]:
    data = getattr(result, "data", None)
    if isinstance(data, list):
        if not data:
            return {}
        first = data[0]
        return first if isinstance(first, dict) else {"value": first}
    if isinstance(data, dict):
        return data
    if isinstance(data, bool):
        return {"value": data}
    return {}


class ContentHistoryOwnerScopeError(RuntimeError):
    error_code = "content_history_owner_scope_unavailable"
    retryable = False




class SupabaseStudioRepository:
    """Owner-scoped persistence through narrow SECURITY DEFINER RPCs."""

    def __init__(self, client: Client) -> None:
        self._client = client

    def list_drafts(self, owner_user_id: str) -> list[dict[str, Any]]:
        result = (
            self._client.table("studio_drafts")
            .select("id,title,payload,asset_url,media_asset_id,payload_fingerprint,status,created_at,updated_at")
            .eq("owner_user_id", owner_user_id)
            .eq("status", "draft")
            .order("updated_at", desc=True)
            .limit(500)
            .execute()
        )
        return [row for row in (getattr(result, "data", None) or []) if isinstance(row, dict)]

    def list_content_history(
        self, owner_user_id: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        # Strict owner scoping is mandatory. If production has not applied the
        # owner_user_id migration, fail permanently; never fall back to shared
        # legacy history. Verify the production schema before enabling Wave 3D.
        bounded_limit = max(1, min(int(limit), 500))
        try:
            result = (
                self._client.table("content_history")
                .select("id,job_id,category,topic,angle,script_text,script_hash,ig_caption,yt_title,yt_description,final_video_url,created_at")
                .eq("owner_user_id", owner_user_id)
                .order("created_at", desc=True)
                .limit(bounded_limit)
                .execute()
            )
        except Exception as error:
            code = str(getattr(error, "code", "") or "")
            message = str(error).lower()
            if "owner_user_id" in message and (
                code == "42703" or "does not exist" in message
            ):
                raise ContentHistoryOwnerScopeError() from None
            raise
        return [
            row for row in (getattr(result, "data", None) or [])
            if isinstance(row, dict)
        ]

    def save_draft(self, owner_user_id: str, draft: dict[str, Any]) -> dict[str, Any]:
        payload = StudioPostPayload.model_validate(draft.get("payload"))
        asset_url = draft.get("asset_url")
        fingerprint = canonical_payload_fingerprint(payload, asset_url)
        asset_id = str(payload.media.asset_id) if payload.media.asset_id else None
        result = self._client.rpc(
            "save_studio_draft",
            {
                "p_owner_user_id": owner_user_id,
                "p_id": str(draft.get("id") or ""),
                "p_title": draft.get("title"),
                "p_payload": payload.model_dump(mode="json"),
                "p_asset_url": asset_url,
                "p_media_asset_id": asset_id,
                "p_payload_fingerprint": fingerprint,
            },
        ).execute()
        return _rpc_data(result)

    def archive_draft(self, owner_user_id: str, draft_id: str) -> bool:
        result = self._client.rpc(
            "archive_studio_draft",
            {"p_owner_user_id": owner_user_id, "p_draft_id": draft_id},
        ).execute()
        data = getattr(result, "data", None)
        if isinstance(data, list):
            return bool(data[0]) if data else False
        return bool(data)

    def list_approvals(self, owner_user_id: str, draft_id: str | None = None) -> list[dict[str, Any]]:
        query = (
            self._client.table("studio_approvals")
            .select("id,draft_id,payload_fingerprint,preflight_idempotency_key,idempotency_key,preflight_checked_at,scheduled_for,target_platforms,status,decision_note,created_at,approved_at,completed_at")
            .eq("owner_user_id", owner_user_id)
            .order("created_at", desc=True)
            .limit(500)
        )
        if draft_id:
            query = query.eq("draft_id", draft_id)
        result = query.execute()
        return [row for row in (getattr(result, "data", None) or []) if isinstance(row, dict)]

    def get_approval(self, owner_user_id: str, approval_id: str) -> dict[str, Any] | None:
        result = (
            self._client.table("studio_approvals")
            .select("id,draft_id,payload_fingerprint,preflight_idempotency_key,idempotency_key,preflight_checked_at,scheduled_for,target_platforms,status,decision_note,created_at,approved_at,completed_at")
            .eq("owner_user_id", owner_user_id)
            .eq("id", approval_id)
            .limit(1)
            .execute()
        )
        rows = getattr(result, "data", None) or []
        return rows[0] if rows and isinstance(rows[0], dict) else None
    def create_approval(
        self,
        owner_user_id: str,
        draft_id: str,
        payload: StudioPostPayload,
        report: PreflightReport,
        checked_at: datetime,
        asset_url: str | None = None,
    ) -> dict[str, Any]:
        fingerprint = canonical_payload_fingerprint(payload, asset_url)
        approval_key = hashlib.sha256(
            f"{owner_user_id}|{draft_id}|{report.idempotency_key}".encode("utf-8")
        ).hexdigest()
        result = self._client.rpc(
            "create_studio_approval",
            {
                "p_owner_user_id": owner_user_id,
                "p_draft_id": draft_id,
                "p_payload_fingerprint": fingerprint,
                "p_preflight_idempotency_key": report.idempotency_key,
                "p_idempotency_key": approval_key,
                "p_preflight_checked_at": checked_at.astimezone(timezone.utc).isoformat() if checked_at else None,
                "p_scheduled_for": payload.scheduled_for.astimezone(timezone.utc).isoformat()
                if payload.scheduled_for else None,
                "p_target_platforms": [platform.value for platform in payload.target_platforms],
            },
        ).execute()
        return _rpc_data(result)

    def decide_approval(
        self,
        owner_user_id: str,
        approval_id: str,
        decision: str,
        checked_at: datetime | None,
        decision_note: str | None = None,
    ) -> dict[str, Any]:
        result = self._client.rpc(
            "decide_studio_approval",
            {
                "p_owner_user_id": owner_user_id,
                "p_approval_id": approval_id,
                "p_decision": decision,
                "p_preflight_checked_at": checked_at.astimezone(timezone.utc).isoformat() if checked_at else None,
                "p_decision_note": decision_note,
            },
        ).execute()
        return _rpc_data(result)

    def complete_dry_run(self, owner_user_id: str, approval_id: str, simulation_id: str) -> dict[str, Any]:
        result = self._client.rpc(
            "complete_studio_dry_run",
            {
                "p_owner_user_id": owner_user_id,
                "p_approval_id": approval_id,
                "p_simulation_id": simulation_id,
            },
        ).execute()
        return _rpc_data(result)

    def list_events(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        result = (
            self._client.table("studio_workflow_events")
            .select("id,draft_id,approval_id,job_id,request_id,event_type,metadata,created_at")
            .eq("owner_user_id", owner_user_id)
            .order("created_at", desc=True)
            .limit(bounded)
            .execute()
        )
        return [row for row in (getattr(result, "data", None) or []) if isinstance(row, dict)]

    def list_schedules(self, owner_user_id: str) -> list[dict[str, Any]]:
        result = (
            self._client.table("studio_automation_schedules")
            .select("id,owner_user_id,target_key,enabled,execution_mode,require_approval,timezone,schedule_slots,next_run_at,last_run_at,last_run_status,last_error_code,last_job_id,updated_at")
            .eq("owner_user_id", owner_user_id)
            .order("target_key")
            .execute()
        )
        return [row for row in (getattr(result, "data", None) or []) if isinstance(row, dict)]

    def list_publish_jobs(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        result = (
            self._client.table("studio_publish_jobs")
            .select("id,group_id,platform,target_key,status,attempts,scheduled_for,created_at,updated_at,completed_at,error_code,platform_post_url,execution_mode,draft_id,approval_id")
            .eq("owner_user_id", owner_user_id)
            .order("created_at", desc=True)
            .limit(bounded)
            .execute()
        )
        return [row for row in (getattr(result, "data", None) or []) if isinstance(row, dict)]

    def save_schedule(self, args: dict[str, Any]) -> dict[str, Any]:
        result = self._client.rpc("save_studio_automation_schedule", args).execute()
        return _rpc_data(result)


    def enqueue_scheduled_job(
        self,
        schedule_id: str,
        run_date: date | str,
        local_time: str,
        scheduled_for: datetime | str,
    ) -> dict[str, Any]:
        result = self._client.rpc(
            "enqueue_scheduled_studio_job",
            {
                "p_schedule_id": schedule_id,
                "p_run_date": run_date.isoformat() if isinstance(run_date, date) else str(run_date),
                "p_local_time": local_time,
                "p_scheduled_for": scheduled_for.isoformat() if isinstance(scheduled_for, datetime) else str(scheduled_for),
            },
        ).execute()
        return _rpc_data(result)

    def list_meta_credentials(
        self, owner_user_id: str, platforms: list[str] | tuple[str, ...]
    ) -> list[dict[str, Any]]:
        allowed = {"facebook", "instagram"}
        requested = tuple(dict.fromkeys(str(item).strip().lower() for item in platforms))
        if not requested or any(item not in allowed for item in requested):
            raise ValueError("Unsupported Meta credential platform.")
        result = (
            self._client.table("platform_connections")
            .select("platform,external_account_id,account_name,connection_status,access_token_ciphertext,granted_scopes,token_expires_at")
            .eq("owner_user_id", owner_user_id)
            .eq("connection_status", "connected")
            .in_("platform", list(requested))
            .order("created_at", desc=True)
            .limit(100)
            .execute()
        )
        return [
            row for row in (getattr(result, "data", None) or [])
            if isinstance(row, dict)
        ]

    def get_meta_credentials(
        self, owner_user_id: str, platforms: list[str] | tuple[str, ...]
    ) -> list[dict[str, Any]]:
        return self.list_meta_credentials(owner_user_id, platforms)

    def claim_publish_job(
        self, owner_user_id: str, job_id: str
    ) -> dict[str, Any] | None:
        result = self._client.rpc(
            "claim_studio_publish_job",
            {"p_owner_user_id": owner_user_id, "p_job_id": job_id},
        ).execute()
        data = getattr(result, "data", None)
        if isinstance(data, list):
            return data[0] if data and isinstance(data[0], dict) else None
        return data if isinstance(data, dict) else None

    def mark_publish_job_started(
        self, owner_user_id: str, job_id: str, fencing_token: int
    ) -> bool:
        result = self._client.rpc(
            "mark_studio_publish_job_started",
            {
                "p_owner_user_id": owner_user_id,
                "p_job_id": job_id,
                "p_fencing_token": int(fencing_token),
            },
        ).execute()
        return bool(_rpc_data(result).get("value"))

    def finish_publish_job(
        self,
        owner_user_id: str,
        job_id: str,
        fencing_token: int,
        result_status: str,
        *,
        error_code: str | None = None,
    ) -> bool:
        if result_status not in {"dry_run_completed", "failed_retryable", "failed_permanent"}:
            raise ValueError("Only DRY_RUN terminal states are allowed.")
        if error_code is not None and not re.fullmatch(r"[a-z0-9_.:-]{1,64}", error_code):
            raise ValueError("Invalid sanitized worker error code.")
        result = self._client.rpc(
            "finish_studio_publish_job",
            {
                "p_owner_user_id": owner_user_id,
                "p_job_id": job_id,
                "p_fencing_token": int(fencing_token),
                "p_status": result_status,
                "p_platform_media_id": None,
                "p_platform_post_url": None,
                "p_error_code": error_code,
            },
        ).execute()
        return bool(_rpc_data(result).get("value"))

    def reconcile_stale_publish_jobs(self, owner_user_id: str) -> int:
        result = self._client.rpc(
            "reconcile_stale_studio_publish_jobs",
            {"p_owner_user_id": owner_user_id},
        ).execute()
        return int(_rpc_data(result).get("value") or 0)


class InMemoryStudioRepository:
    """Thread-safe owner-scoped repository used only by deterministic unit tests."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._drafts: dict[tuple[str, str], dict[str, Any]] = {}
        self._approvals: dict[tuple[str, str], dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._schedules: dict[tuple[str, str], dict[str, Any]] = {}
        self._jobs: list[dict[str, Any]] = []
        self._content_history: list[dict[str, Any]] = []

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def _event(self, owner_user_id: str, event_type: str, **fields: Any) -> None:
        self._events.append({
            "id": str(uuid4()),
            "owner_user_id": owner_user_id,
            "event_type": event_type,
            "metadata": fields.pop("metadata", {}),
            "created_at": self._now().isoformat(),
            **fields,
        })


    def _cancel_jobs_for_approval(
        self, owner_user_id: str, approval_id: str, error_code: str
    ) -> int:
        now = self._now().isoformat()
        changed = 0
        for job in self._jobs:
            if (
                job.get("owner_user_id") == owner_user_id
                and job.get("approval_id") == approval_id
                and job.get("status") in {"queued", "preparing", "failed_retryable"}
            ):
                job.update(
                    status="cancelled",
                    error_code=error_code,
                    locked_until=None,
                    completed_at=now,
                    updated_at=now,
                )
                changed += 1
        return changed

    def _publish_snapshot_valid(self, job: dict[str, Any]) -> bool:
        target = str(job.get("target_key") or "")
        if not target.endswith("_publish"):
            return True
        owner = str(job.get("owner_user_id") or "")
        approval_id = str(job.get("approval_id") or "")
        draft_id = str(job.get("draft_id") or "")
        approval = self._approvals.get((owner, approval_id))
        draft = self._drafts.get((owner, draft_id))
        payload = job.get("payload")
        if not approval or not draft or not isinstance(payload, dict):
            return False
        if approval.get("status") != "approved":
            return False
        if approval.get("draft_id") != draft_id:
            return False
        if draft.get("status") != "draft" or draft.get("archived_at") is not None:
            return False
        fingerprint = approval.get("payload_fingerprint")
        if (
            not fingerprint
            or draft.get("payload_fingerprint") != fingerprint
            or job.get("payload_fingerprint") != fingerprint
        ):
            return False
        if job.get("execution_mode") != "dry_run" or payload.get("execution_mode") != "dry_run":
            return False
        if payload.get("snapshot_source") != "studio_approval":
            return False
        if payload.get("approval_id") != approval_id or payload.get("draft_id") != draft_id:
            return False
        if payload.get("target_key") != target or payload.get("platform") != job.get("platform"):
            return False
        if payload.get("payload_fingerprint") != fingerprint:
            return False
        if payload.get("preflight_idempotency_key") != approval.get("preflight_idempotency_key"):
            return False
        if payload.get("draft_snapshot") != draft.get("payload"):
            return False
        if job.get("media_asset_id") != draft.get("media_asset_id"):
            return False
        if job.get("scheduled_for") != approval.get("scheduled_for"):
            return False
        if job.get("platform") not in (approval.get("target_platforms") or []):
            return False
        expected_target = (
            "facebook_news_publish" if job.get("platform") == "facebook"
            else "instagram_reels_publish" if job.get("platform") == "instagram"
            else None
        )
        return target == expected_target

    def list_content_history(
        self, owner_user_id: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = [
                dict(row) for row in self._content_history
                if row.get("owner_user_id") == owner_user_id
            ]
            rows.sort(key=lambda row: row.get("created_at") or "", reverse=True)
            return rows[:bounded_limit]

    def list_drafts(self, owner_user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = [
                dict(row) for (owner, _), row in self._drafts.items()
                if owner == owner_user_id and row["status"] == "draft"
            ]
            return sorted(rows, key=lambda row: row["updated_at"], reverse=True)


    def save_draft(self, owner_user_id: str, draft: dict[str, Any]) -> dict[str, Any]:
        payload = StudioPostPayload.model_validate(draft.get("payload"))
        fingerprint = canonical_payload_fingerprint(payload, draft.get("asset_url"))
        draft_id = str(draft.get("id") or "").strip()
        if not draft_id or len(draft_id) > 128:
            raise ValueError("Invalid draft id.")
        key = (owner_user_id, draft_id)
        now = self._now().isoformat()
        with self._lock:
            existing = self._drafts.get(key)
            if existing and existing["payload_fingerprint"] != fingerprint:
                for approval in self._approvals.values():
                    if (
                        approval["owner_user_id"] == owner_user_id
                        and approval["draft_id"] == draft_id
                        and approval["status"] in {"pending", "approved"}
                    ):
                        approval.update(status="superseded", completed_at=now)
                        self._cancel_jobs_for_approval(
                            owner_user_id, approval["id"], "draft_revision_changed"
                        )
                self._event(owner_user_id, "draft_revision_superseded", draft_id=draft_id)
            row = {
                "id": draft_id,
                "owner_user_id": owner_user_id,
                "title": draft.get("title"),
                "payload": payload.model_dump(mode="json"),
                "asset_url": draft.get("asset_url"),
                "media_asset_id": str(payload.media.asset_id) if payload.media.asset_id else None,
                "payload_fingerprint": fingerprint,
                "status": "draft",
                "created_at": existing["created_at"] if existing else now,
                "updated_at": now,
                "archived_at": None,
            }
            self._drafts[key] = row
            self._event(owner_user_id, "draft_saved", draft_id=draft_id, metadata={"payload_fingerprint": fingerprint})
            return dict(row)

    def archive_draft(self, owner_user_id: str, draft_id: str) -> bool:
        key = (owner_user_id, draft_id)
        with self._lock:
            row = self._drafts.get(key)
            if not row or row["status"] == "archived":
                return False
            now = self._now().isoformat()
            row.update(status="archived", archived_at=now, updated_at=now)
            cancelled = 0
            for approval in self._approvals.values():
                if (
                    approval["owner_user_id"] == owner_user_id
                    and approval["draft_id"] == draft_id
                    and approval["status"] in {"pending", "approved"}
                ):
                    approval.update(status="cancelled", completed_at=now)
                    cancelled += self._cancel_jobs_for_approval(
                        owner_user_id, approval["id"], "draft_archived"
                    )
            self._event(owner_user_id, "draft_archived", draft_id=draft_id, metadata={"cancelled_jobs": cancelled})
            return True
    def list_approvals(self, owner_user_id: str, draft_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = [
                dict(row) for (owner, _), row in self._approvals.items()
                if owner == owner_user_id and (draft_id is None or row["draft_id"] == draft_id)
            ]
            return sorted(rows, key=lambda row: row["created_at"], reverse=True)

    def get_approval(self, owner_user_id: str, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._approvals.get((owner_user_id, approval_id))
            return dict(row) if row else None


    def create_approval(
        self, owner_user_id: str, draft_id: str, payload: StudioPostPayload,
        report: PreflightReport, checked_at: datetime, asset_url: str | None = None,
    ) -> dict[str, Any]:
        if report.overall_status != "ready_for_dry_run":
            raise ValueError("A fully ready preflight is required.")
        if checked_at.tzinfo is None or (self._now() - checked_at.astimezone(timezone.utc)).total_seconds() > 900:
            raise ValueError("Preflight is missing or expired.")
        if payload.scheduled_for is None or payload.scheduled_for <= self._now():
            raise ValueError("Approval schedule must be in the future.")
        if "youtube" in [p.value for p in payload.target_platforms]:
            raise ValueError("YouTube approvals are outside the current Facebook/Instagram publishing phase.")
        fingerprint = canonical_payload_fingerprint(payload, asset_url)
        key_hash = hashlib.sha256(f"{owner_user_id}|{draft_id}|{report.idempotency_key}".encode()).hexdigest()
        key = (owner_user_id, draft_id)
        with self._lock:
            draft = self._drafts.get(key)
            if not draft or draft["status"] != "draft" or draft["payload_fingerprint"] != fingerprint:
                raise ValueError("Draft revision changed; save and preflight again.")
            for approval in self._approvals.values():
                if approval["owner_user_id"] == owner_user_id and approval["idempotency_key"] == key_hash:
                    return dict(approval)
            for approval in self._approvals.values():
                if (
                    approval["owner_user_id"] == owner_user_id
                    and approval["draft_id"] == draft_id
                    and approval["status"] in {"pending", "approved"}
                ):
                    approval.update(status="superseded", completed_at=self._now().isoformat())
                    self._cancel_jobs_for_approval(
                        owner_user_id, approval["id"], "approval_superseded"
                    )
            now = self._now().isoformat()
            approval = {
                "id": str(uuid4()),
                "owner_user_id": owner_user_id,
                "draft_id": draft_id,
                "payload_fingerprint": fingerprint,
                "preflight_idempotency_key": report.idempotency_key,
                "idempotency_key": key_hash,
                "preflight_checked_at": checked_at.astimezone(timezone.utc).isoformat(),
                "scheduled_for": payload.scheduled_for.astimezone(timezone.utc).isoformat(),
                "target_platforms": [p.value for p in payload.target_platforms],
                "status": "pending",
                "created_at": now,
                "approved_at": None,
                "completed_at": None,
            }
            self._approvals[(owner_user_id, approval["id"])] = approval
            self._event(owner_user_id, "approval_requested", draft_id=draft_id, approval_id=approval["id"])
            return dict(approval)

    def decide_approval(
        self, owner_user_id: str, approval_id: str, decision: str,
        checked_at: datetime | None, decision_note: str | None = None,
    ) -> dict[str, Any]:
        if decision not in {"approved", "rejected"}:
            raise ValueError("Unsupported approval decision.")
        with self._lock:
            approval = self._approvals.get((owner_user_id, approval_id))
            if not approval or approval["status"] != "pending":
                raise ValueError("Approval is not pending.")
            draft = self._drafts.get((owner_user_id, approval["draft_id"]))
            if (
                not draft
                or draft["status"] != "draft"
                or draft.get("archived_at") is not None
                or draft["payload_fingerprint"] != approval["payload_fingerprint"]
            ):
                approval.update(status="superseded", completed_at=self._now().isoformat())
                self._cancel_jobs_for_approval(owner_user_id, approval_id, "approval_superseded")
                raise ValueError("Draft revision changed; approval was superseded.")
            if decision == "approved":
                if checked_at is None or checked_at.tzinfo is None or (self._now() - checked_at.astimezone(timezone.utc)).total_seconds() > 900:
                    raise ValueError("A fresh server-side preflight is required.")
                if datetime.fromisoformat(approval["scheduled_for"]) <= self._now():
                    approval.update(status="superseded", completed_at=self._now().isoformat())
                    self._cancel_jobs_for_approval(owner_user_id, approval_id, "approval_superseded")
                    raise ValueError("Approval schedule expired.")

            now = self._now().isoformat()
            approval.update(
                status=decision,
                decision_note=(decision_note or "")[:500] or None,
                preflight_checked_at=checked_at.astimezone(timezone.utc).isoformat() if decision == "approved" and checked_at else approval["preflight_checked_at"],
                approved_at=now if decision == "approved" else None,
                completed_at=now if decision == "rejected" else None,
            )

            if decision == "rejected":
                self._cancel_jobs_for_approval(owner_user_id, approval_id, "approval_rejected")
            else:
                for platform in sorted(set(approval["target_platforms"]) & {"facebook", "instagram"}):
                    target_key = "facebook_news_publish" if platform == "facebook" else "instagram_reels_publish"
                    payload = {
                        "schema_version": 1,
                        "snapshot_source": "studio_approval",
                        "approval_id": approval_id,
                        "draft_id": approval["draft_id"],
                        "target_key": target_key,
                        "platform": platform,
                        "execution_mode": "dry_run",
                        "payload_fingerprint": approval["payload_fingerprint"],
                        "preflight_idempotency_key": approval["preflight_idempotency_key"],
                        "scheduled_for": approval["scheduled_for"],
                        "media_asset_id": draft.get("media_asset_id"),
                        "draft_snapshot": deepcopy(draft["payload"]),
                    }
                    idempotency_key = hashlib.md5(
                        f"studio-approval-publish|{approval_id}|{platform}".encode("utf-8")
                    ).hexdigest()
                    if any(
                        job.get("owner_user_id") == owner_user_id
                        and job.get("idempotency_key") == idempotency_key
                        and job.get("platform") == platform
                        for job in self._jobs
                    ):
                        continue
                    job_id = str(uuid4())
                    self._jobs.append({
                        "id": job_id,
                        "job_id": job_id,
                        "group_id": approval_id,
                        "owner_user_id": owner_user_id,
                        "platform": platform,
                        "target_key": target_key,
                        "idempotency_key": idempotency_key,
                        "payload": payload,
                        "media_asset_id": draft.get("media_asset_id"),
                        "status": "queued",
                        "scheduled_for": approval["scheduled_for"],
                        "execution_mode": "dry_run",
                        "fencing_token": 0,
                        "draft_id": approval["draft_id"],
                        "approval_id": approval_id,
                        "payload_fingerprint": approval["payload_fingerprint"],
                        "attempts": 0,
                        "max_attempts": 5,
                        "locked_until": None,
                        "publish_started_at": None,
                        "created_at": now,
                        "updated_at": now,
                        "completed_at": None,
                        "error_code": None,
                    })
            self._event(owner_user_id, f"approval_{decision}", draft_id=approval["draft_id"], approval_id=approval_id)
            return dict(approval)

    def complete_dry_run(self, owner_user_id: str, approval_id: str, simulation_id: str) -> dict[str, Any]:
        with self._lock:
            approval = self._approvals.get((owner_user_id, approval_id))
            if not approval or approval["status"] != "approved":
                raise ValueError("Only an approved request can complete a dry run.")
            draft = self._drafts.get((owner_user_id, approval["draft_id"]))
            if (
                not draft
                or draft["status"] != "draft"
                or draft.get("archived_at") is not None
                or draft["payload_fingerprint"] != approval["payload_fingerprint"]
            ):
                approval.update(status="superseded", completed_at=self._now().isoformat())
                self._cancel_jobs_for_approval(owner_user_id, approval_id, "approval_superseded")
                self._event(owner_user_id, "approval_superseded", draft_id=approval["draft_id"], approval_id=approval_id)
                return {"id": approval_id, "status": "superseded"}
            jobs = [
                job for job in self._jobs
                if job.get("owner_user_id") == owner_user_id
                and job.get("approval_id") == approval_id
            ]
            if any(job.get("status") in {"publishing", "uncertain"} for job in jobs):
                raise ValueError("A publish job is already running or uncertain.")
            now = self._now().isoformat()
            cancelled = self._cancel_jobs_for_approval(
                owner_user_id, approval_id, "completed_via_manual_dry_run"
            )
            approval.update(status="dry_run_completed", completed_at=now)
            self._event(
                owner_user_id, "dry_run_completed", draft_id=approval["draft_id"],
                approval_id=approval_id,
                metadata={"simulation_id": simulation_id[:120], "cancelled_jobs": cancelled},
            )
            return {"id": approval_id, "status": "dry_run_completed", "completed_at": now}
    def list_events(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = [dict(row) for row in self._events if row["owner_user_id"] == owner_user_id]
            return sorted(rows, key=lambda row: row["created_at"], reverse=True)[:max(1, min(int(limit), 500))]

    def list_schedules(self, owner_user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for (owner, _), row in self._schedules.items() if owner == owner_user_id]

    def save_schedule(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("p_execution_mode") != "dry_run":
            raise ValueError("Live automation is not enabled.")
        if args.get("p_require_approval", True) is not True:
            raise ValueError("Owner approval is mandatory for every publication in this phase.")
        owner = str(args["p_owner_user_id"])
        target = str(args["p_target_key"])
        if target not in {"facebook_news_generate", "facebook_news_publish", "instagram_reels_generate", "instagram_reels_publish"}:
            raise ValueError("Unsupported automation target.")
        key = (owner, target)
        with self._lock:
            old = self._schedules.get(key, {})
            row = {
                "id": old.get("id", str(uuid4())),
                "owner_user_id": owner,
                "target_key": target,
                "enabled": bool(args.get("p_enabled")),
                "execution_mode": "dry_run",
                "require_approval": bool(args.get("p_require_approval", True)),
                "timezone": args.get("p_timezone", "Asia/Amman"),
                "schedule_slots": args.get("p_schedule_slots", []),
                "next_run_at": args.get("p_next_run_at"),
                "updated_at": self._now().isoformat(),
            }
            self._schedules[key] = row
            self._event(owner, "automation_schedule_saved", metadata={"target_key": target, "enabled": row["enabled"], "execution_mode": "dry_run"})
            return dict(row)

    def list_meta_credentials(
        self, owner_user_id: str, platforms: list[str] | tuple[str, ...]
    ) -> list[dict[str, Any]]:
        # The in-memory repository deliberately has no credential store.
        if any(item not in {"facebook", "instagram"} for item in platforms):
            raise ValueError("Unsupported Meta credential platform.")
        return []

    def get_meta_credentials(
        self, owner_user_id: str, platforms: list[str] | tuple[str, ...]
    ) -> list[dict[str, Any]]:
        return self.list_meta_credentials(owner_user_id, platforms)

    def enqueue_scheduled_job(
        self,
        schedule_id: str,
        run_date: date | str,
        local_time: str,
        scheduled_for: datetime | str,
    ) -> dict[str, Any]:
        try:
            day = date.fromisoformat(run_date) if isinstance(run_date, str) else run_date
            expected_time = time.fromisoformat(local_time)
            expected = (
                datetime.fromisoformat(scheduled_for.replace("Z", "+00:00"))
                if isinstance(scheduled_for, str)
                else scheduled_for
            )
            if expected.tzinfo is None:
                raise ValueError
            expected = expected.astimezone(timezone.utc)
            amman = ZoneInfo("Asia/Amman")
            canonical = datetime.combine(day, expected_time, tzinfo=amman).astimezone(timezone.utc)
        except (TypeError, ValueError):
            raise ValueError("Invalid scheduled slot.") from None
        if abs((expected - canonical).total_seconds()) > 1:
            raise ValueError("Scheduled timestamp does not match Asia/Amman slot.")

        with self._lock:
            schedule = next(
                (row for row in self._schedules.values() if row.get("id") == schedule_id),
                None,
            )
            if not schedule or not schedule.get("enabled"):
                return {"status": "disabled", "job_ids": []}
            if schedule.get("execution_mode") != "dry_run" or schedule.get("timezone") != "Asia/Amman":
                raise ValueError("Only enabled Asia/Amman DRY_RUN schedules are supported.")
            weekday = day.weekday()
            slot_enabled = any(
                isinstance(slot, dict)
                and slot.get("local_time") == local_time
                and weekday in (slot.get("weekdays") or [])
                for slot in (schedule.get("schedule_slots") or [])
            )
            if not slot_enabled:
                return {"status": "slot_not_enabled", "job_ids": []}
            if abs((self._now() - canonical).total_seconds()) > 1500:
                return {"status": "outside_dispatch_window", "job_ids": []}

            target = str(schedule["target_key"])
            if target in {"facebook_news_publish", "instagram_reels_publish"}:
                platform = "facebook" if target.startswith("facebook_") else "instagram"
                now_dt = self._now()
                ready = []
                for job in self._jobs:
                    if (
                        job.get("owner_user_id") != schedule["owner_user_id"]
                        or job.get("target_key") != target
                        or job.get("platform") != platform
                        or job.get("execution_mode") != "dry_run"
                        or job.get("status") not in {"queued", "failed_retryable"}
                        or job.get("attempts", 0) >= job.get("max_attempts", 5)
                        or not self._publish_snapshot_valid(job)
                    ):
                        continue
                    due_at = datetime.fromisoformat(job["scheduled_for"]).astimezone(timezone.utc)
                    if due_at <= now_dt:
                        ready.append(job)
                ready.sort(key=lambda item: (item.get("scheduled_for", ""), item.get("created_at", "")))
                job_ids = [job["id"] for job in ready]
                status = "approved_jobs_ready" if job_ids else "skipped_waiting_approval"
                schedule.update(
                    last_run_at=now_dt.isoformat(),
                    last_run_status=status,
                    last_error_code=None,
                    last_job_id=job_ids[0] if job_ids else None,
                )
                return {"status": status, "job_ids": job_ids, "job_id": job_ids[0] if job_ids else None}

            platform = "facebook" if target.startswith("facebook_") else "instagram"
            slot_key = f"{day.isoformat()}:{local_time}"
            idempotency_key = hashlib.sha256(f"{target}|{slot_key}".encode("utf-8")).hexdigest()
            existing = next(
                (
                    row for row in self._jobs
                    if row.get("owner_user_id") == schedule["owner_user_id"]
                    and row.get("idempotency_key") == idempotency_key
                ),
                None,
            )
            if existing:
                return {"status": "existing", "job_id": existing["id"], "job_ids": [existing["id"]]}

            job_id = str(uuid4())
            now = self._now().isoformat()
            job = {
                "id": job_id,
                "job_id": job_id,
                "group_id": str(uuid4()),
                "owner_user_id": schedule["owner_user_id"],
                "platform": platform,
                "target_key": target,
                "idempotency_key": idempotency_key,
                "payload": {
                    "target_key": target,
                    "schedule_id": schedule_id,
                    "slot_key": slot_key,
                    "scheduled_for": canonical.isoformat(),
                    "execution_mode": "dry_run",
                    "require_approval": bool(schedule.get("require_approval", True)),
                },
                "status": "queued",
                "execution_mode": "dry_run",
                "scheduled_for": canonical.isoformat(),
                "attempts": 0,
                "max_attempts": 5,
                "fencing_token": 0,
                "locked_until": None,
                "publish_started_at": None,
                "created_at": now,
                "updated_at": now,
                "completed_at": None,
                "error_code": None,
            }
            self._jobs.append(job)
            schedule.update(
                last_run_at=now,
                last_run_status="queued",
                last_error_code=None,
                last_job_id=job_id,
            )
            self._event(
                schedule["owner_user_id"],
                "scheduled_job_enqueued",
                job_id=job_id,
                metadata={"target_key": target, "slot_key": slot_key},
            )
            return {"status": "queued", "job_id": job_id, "job_ids": [job_id]}

    def claim_publish_job(
        self, owner_user_id: str, job_id: str
    ) -> dict[str, Any] | None:
        with self._lock:
            job = next(
                (row for row in self._jobs if row.get("id") == job_id and row.get("owner_user_id") == owner_user_id),
                None,
            )
            if not job or job.get("execution_mode") != "dry_run":
                return None
            if not self._publish_snapshot_valid(job):
                return None
            if job.get("attempts", 0) >= job.get("max_attempts", 5):
                return None
            now = self._now()
            due = not job.get("scheduled_for") or datetime.fromisoformat(job["scheduled_for"]).astimezone(timezone.utc) <= now
            retryable = job.get("status") in {"queued", "failed_retryable"}
            expired_preparing = (
                job.get("status") == "preparing"
                and job.get("locked_until")
                and datetime.fromisoformat(job["locked_until"]).astimezone(timezone.utc) < now
                and not job.get("publish_started_at")
            )
            if not due or not (retryable or expired_preparing):
                return None
            job.update(
                status="preparing",
                attempts=job.get("attempts", 0) + 1,
                fencing_token=job.get("fencing_token", 0) + 1,
                locked_until=(now + timedelta(minutes=10)).isoformat(),
                publish_started_at=None,
                updated_at=now.isoformat(),
            )
            return dict(job)

    def mark_publish_job_started(
        self, owner_user_id: str, job_id: str, fencing_token: int
    ) -> bool:
        with self._lock:
            job = next(
                (row for row in self._jobs if row.get("id") == job_id and row.get("owner_user_id") == owner_user_id),
                None,
            )
            if (
                not job
                or job.get("status") != "preparing"
                or job.get("fencing_token") != fencing_token
                or not self._publish_snapshot_valid(job)
            ):
                return False
            now = self._now()
            locked_until = datetime.fromisoformat(job["locked_until"]).astimezone(timezone.utc)
            if locked_until <= now:
                return False
            job.update(
                status="publishing",
                publish_started_at=now.isoformat(),
                locked_until=(now + timedelta(minutes=10)).isoformat(),
                updated_at=now.isoformat(),
            )
            return True

    def finish_publish_job(
        self,
        owner_user_id: str,
        job_id: str,
        fencing_token: int,
        result_status: str,
        *,
        error_code: str | None = None,
    ) -> bool:
        if result_status not in {"dry_run_completed", "failed_retryable", "failed_permanent"}:
            raise ValueError("Only DRY_RUN terminal states are allowed.")
        if error_code is not None and not re.fullmatch(r"[a-z0-9_.:-]{1,64}", error_code):
            raise ValueError("Invalid sanitized worker error code.")
        with self._lock:
            job = next(
                (row for row in self._jobs if row.get("id") == job_id and row.get("owner_user_id") == owner_user_id),
                None,
            )
            if (
                not job
                or job.get("status") != "publishing"
                or job.get("fencing_token") != fencing_token
                or not self._publish_snapshot_valid(job)
            ):
                return False
            now = self._now().isoformat()
            job.update(
                status=result_status,
                error_code=error_code,
                locked_until=None,
                completed_at=now if result_status in {"dry_run_completed", "failed_permanent"} else None,
                updated_at=now,
            )
            if result_status == "dry_run_completed" and job.get("approval_id"):
                approval_id = job["approval_id"]
                group_jobs = [
                    row for row in self._jobs
                    if row.get("owner_user_id") == owner_user_id
                    and row.get("approval_id") == approval_id
                ]
                if group_jobs and all(row.get("status") == "dry_run_completed" for row in group_jobs):
                    approval = self._approvals.get((owner_user_id, approval_id))
                    if approval and approval.get("status") == "approved":
                        approval.update(status="dry_run_completed", completed_at=now)
            return True

    def reconcile_stale_publish_jobs(self, owner_user_id: str) -> int:
        changed = 0
        now = self._now()
        with self._lock:
            for job in self._jobs:
                if job.get("owner_user_id") != owner_user_id:
                    continue
                locked_until = job.get("locked_until")
                if job.get("status") not in {"preparing", "publishing"} or not locked_until:
                    continue
                try:
                    expired = datetime.fromisoformat(locked_until).astimezone(timezone.utc) < now
                except (TypeError, ValueError):
                    expired = True
                if not expired:
                    continue
                job.update(
                    status="failed_retryable",
                    error_code="dry_run_lease_expired",
                    locked_until=None,
                    updated_at=now.isoformat(),
                )
                changed += 1
        return changed

    def list_publish_jobs(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = [dict(row) for row in self._jobs if row.get("owner_user_id") == owner_user_id]
            return sorted(rows, key=lambda row: row.get("created_at", ""), reverse=True)[:max(1, min(int(limit), 500))]
