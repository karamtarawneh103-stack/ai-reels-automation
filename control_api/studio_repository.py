from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from threading import RLock
from uuid import uuid4
from typing import Any, Protocol

from supabase import Client

from .studio_fingerprint import canonical_payload_fingerprint
from .studio_models import PreflightReport, StudioPostPayload


class StudioRepository(Protocol):
    def list_drafts(self, owner_user_id: str) -> list[dict[str, Any]]: ...
    def save_draft(self, owner_user_id: str, draft: dict[str, Any]) -> dict[str, Any]: ...
    def archive_draft(self, owner_user_id: str, draft_id: str) -> bool: ...
    def list_approvals(self, owner_user_id: str, draft_id: str | None = None) -> list[dict[str, Any]]: ...
    def get_approval(self, owner_user_id: str, approval_id: str) -> dict[str, Any] | None: ...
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
            .select("id,target_key,enabled,execution_mode,require_approval,timezone,schedule_slots,next_run_at,last_run_at,last_run_status,last_error_code,last_job_id,updated_at")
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


class InMemoryStudioRepository:
    """Thread-safe owner-scoped repository used only by deterministic unit tests."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._drafts: dict[tuple[str, str], dict[str, Any]] = {}
        self._approvals: dict[tuple[str, str], dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._schedules: dict[tuple[str, str], dict[str, Any]] = {}
        self._jobs: list[dict[str, Any]] = []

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
                    if approval["owner_user_id"] == owner_user_id and approval["draft_id"] == draft_id and approval["status"] in {"pending", "approved"}:
                        approval["status"] = "superseded"
                        approval["completed_at"] = now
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
                if approval["owner_user_id"] == owner_user_id and approval["draft_id"] == draft_id and approval["status"] in {"pending", "approved"}:
                    approval.update(status="cancelled", completed_at=now)
                    cancelled += 1
            self._event(owner_user_id, "draft_archived", draft_id=draft_id, metadata={"cancelled_approvals": cancelled})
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
                if approval["owner_user_id"] == owner_user_id and approval["draft_id"] == draft_id and approval["status"] in {"pending", "approved"}:
                    approval.update(status="superseded", completed_at=self._now().isoformat())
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
            if not draft or draft["status"] != "draft" or draft["payload_fingerprint"] != approval["payload_fingerprint"]:
                approval.update(status="superseded", completed_at=self._now().isoformat())
                raise ValueError("Draft revision changed; approval was superseded.")
            if decision == "approved":
                if checked_at is None or checked_at.tzinfo is None or (self._now() - checked_at.astimezone(timezone.utc)).total_seconds() > 900:
                    raise ValueError("A fresh server-side preflight is required.")
                if datetime.fromisoformat(approval["scheduled_for"]) <= self._now():
                    approval.update(status="superseded", completed_at=self._now().isoformat())
                    for job in self._jobs:
                        if job.get("approval_id") == approval_id and job.get("status") in {"queued", "preparing"}:
                            job.update(status="cancelled", error_code="approval_superseded", locked_until=None, completed_at=self._now().isoformat())
                    raise ValueError("Approval schedule expired.")
            now = self._now().isoformat()
            approval.update(
                status=decision,
                decision_note=(decision_note or "")[:500] or None,
                preflight_checked_at=checked_at.astimezone(timezone.utc).isoformat() if decision == "approved" and checked_at else approval["preflight_checked_at"],
                approved_at=now if decision == "approved" else None,
                completed_at=now if decision == "rejected" else None,
            )
            self._event(owner_user_id, f"approval_{decision}", draft_id=approval["draft_id"], approval_id=approval_id)
            return dict(approval)

    def complete_dry_run(self, owner_user_id: str, approval_id: str, simulation_id: str) -> dict[str, Any]:
        with self._lock:
            approval = self._approvals.get((owner_user_id, approval_id))
            if not approval or approval["status"] != "approved":
                raise ValueError("Only an approved request can complete a dry run.")
            draft = self._drafts.get((owner_user_id, approval["draft_id"]))
            if not draft or draft["status"] != "draft" or draft["payload_fingerprint"] != approval["payload_fingerprint"]:
                approval.update(status="superseded", completed_at=self._now().isoformat())
                self._event(owner_user_id, "approval_superseded", draft_id=approval["draft_id"], approval_id=approval_id)
                return {"id": approval_id, "status": "superseded"}
            now = self._now().isoformat()
            approval.update(status="dry_run_completed", completed_at=now)
            self._event(owner_user_id, "dry_run_completed", draft_id=approval["draft_id"], approval_id=approval_id, metadata={"simulation_id": simulation_id[:120]})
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

    def list_publish_jobs(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = [dict(row) for row in self._jobs if row.get("owner_user_id") == owner_user_id]
            return sorted(rows, key=lambda row: row.get("created_at", ""), reverse=True)[:max(1, min(int(limit), 500))]
