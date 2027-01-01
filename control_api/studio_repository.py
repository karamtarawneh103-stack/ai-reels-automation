from __future__ import annotations

import hashlib
from copy import deepcopy
import re
from datetime import date, datetime, time, timezone, timedelta
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from supabase import Client

from .studio_fingerprint import canonical_payload_fingerprint
from .studio_media import MAX_MEDIA_BYTES, has_valid_media_signature
from .studio_models import MediaType, PreflightReport, StudioPostPayload

APPROVED_META_ACCOUNT_IDS = {
    "facebook": "1626432154290530",
    "instagram": "17841403590067206",
}


SCHEDULER_TICK_OUTCOMES = frozenset({"completed", "no_op", "failed", "blocked", "busy"})
SCHEDULER_TICK_MAX_AGE_SECONDS = 600  # consume_studio_scheduler_tick enforces the same value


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
    def auto_approve_studio_approval(self, owner_user_id: str, approval_id: str) -> dict[str, Any]: ...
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
    def finish_publish_job(
        self, owner_user_id: str, job_id: str, fencing_token: int, result_status: str,
        *, error_code: str | None = None, platform_media_id: str | None = None,
        platform_post_url: str | None = None,
    ) -> bool: ...
    def upload_generated_media(
        self, owner_user_id: str, draft_id: str, local_path: str | Path,
        *, duration_sec: float, aspect_ratio: float,
    ) -> dict[str, Any]: ...
    def upload_media_asset(
        self, owner_user_id: str, local_path: str | Path,
        *, original_filename: str = "generated-reel.mp4",
        duration_sec: float, width: int, height: int,
    ) -> dict[str, Any]: ...
    def delete_media_asset(
        self, owner_user_id: str, asset_id: str, *, storage_path: str | None = None,
    ) -> None: ...
    def get_media_asset(self, owner_user_id: str, asset_id: str) -> dict[str, Any] | None: ...
    def download_media_asset(self, owner_user_id: str, asset_id: str) -> dict[str, Any]: ...
    def create_signed_media_url(self, owner_user_id: str, asset_id: str, *, expires_in: int = 900) -> str: ...
    def reconcile_stale_publish_jobs(self, owner_user_id: str) -> int: ...
    def consume_scheduler_tick(self, tick_id: str) -> bool: ...
    def finish_scheduler_tick(self, tick_id: str, outcome: str, detail: dict[str, Any]) -> bool: ...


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

    def upload_generated_media(
        self,
        owner_user_id: str,
        draft_id: str,
        local_path: str | Path,
        *,
        duration_sec: float,
        aspect_ratio: float,
    ) -> dict[str, Any]:
        path = Path(local_path)
        if not path.is_file() or path.suffix.lower() != ".mp4":
            raise ValueError("Generated media must be a local MP4 file.")
        size_bytes = path.stat().st_size
        if not 0 < size_bytes <= MAX_MEDIA_BYTES:
            raise ValueError("Generated media exceeds the supported size.")
        if not has_valid_media_signature("video/mp4", path.read_bytes()[:32]):
            raise ValueError("Generated media signature is invalid.")
        if not 3 <= float(duration_sec) <= 90 or abs(float(aspect_ratio) - (9 / 16)) > 0.01:
            raise ValueError("Generated reel dimensions or duration are invalid.")

        draft = next(
            (row for row in self.list_drafts(owner_user_id) if str(row.get("id")) == str(draft_id)),
            None,
        )
        if not draft:
            raise ValueError("Generated draft was not found for this owner.")
        payload = StudioPostPayload.model_validate(draft.get("payload"))
        if "instagram" not in {item.value for item in payload.target_platforms}:
            raise ValueError("Generated reel draft does not target Instagram.")

        asset_id = str(uuid4())
        storage_path = f"{owner_user_id}/{asset_id}.mp4"
        now = datetime.now(timezone.utc).isoformat()
        bucket = self._client.storage.from_("studio-media")
        uploaded = False
        row_created = False
        try:
            bucket.upload(
                storage_path,
                path.read_bytes(),
                file_options={"content-type": "video/mp4", "upsert": "false"},
            )
            uploaded = True
            inserted = (
                self._client.table("studio_media_assets")
                .insert({
                    "id": asset_id,
                    "owner_user_id": owner_user_id,
                    "storage_path": storage_path,
                    "original_filename": "generated-reel.mp4",
                    "media_type": "video",
                    "mime_type": "video/mp4",
                    "size_bytes": size_bytes,
                    "status": "ready",
                    "created_at": now,
                    "updated_at": now,
                })
                .select("id")
                .execute()
            )
            if len(getattr(inserted, "data", None) or []) != 1:
                raise RuntimeError("Generated media asset row was not created.")
            row_created = True
            payload.media = payload.media.model_copy(update={
                "media_type": MediaType.VIDEO,
                "mime_type": "video/mp4",
                "size_mb": size_bytes / (1024 * 1024),
                "duration_sec": float(duration_sec),
                "aspect_ratio": float(aspect_ratio),
                "has_public_url": False,
                "asset_id": UUID(asset_id),
            })
            saved_draft = self.save_draft(
                owner_user_id,
                {
                    **draft,
                    "payload": payload.model_dump(mode="json"),
                    "asset_url": None,
                },
            )
            return {
                "asset_id": asset_id,
                "status": "ready",
                "storage_path": storage_path,
                "size_bytes": size_bytes,
                "draft": saved_draft,
            }
        except Exception:
            if row_created:
                try:
                    self._client.table("studio_media_assets").delete().eq("id", asset_id).eq("owner_user_id", owner_user_id).execute()
                except Exception:
                    pass
            if uploaded:
                try:
                    bucket.remove([storage_path])
                except Exception:
                    pass
            raise

    def upload_media_asset(
        self,
        owner_user_id: str,
        local_path: str | Path,
        *,
        original_filename: str = "generated-reel.mp4",
        duration_sec: float,
        width: int,
        height: int,
    ) -> dict[str, Any]:
        path = Path(local_path)
        if not path.is_file() or path.suffix.lower() != ".mp4":
            raise ValueError("Generated media must be a local MP4 file.")
        data = path.read_bytes()
        size_bytes = len(data)
        if not 0 < size_bytes <= MAX_MEDIA_BYTES:
            raise ValueError("Generated media exceeds the supported size.")
        if not has_valid_media_signature("video/mp4", data[:32]):
            raise ValueError("Generated media signature is invalid.")
        duration_value = float(duration_sec)
        width_value = int(width)
        height_value = int(height)
        if not 3 <= duration_value <= 90 or width_value <= 0 or height_value <= 0:
            raise ValueError("Generated reel dimensions or duration are invalid.")

        asset_id = str(uuid4())
        storage_path = f"{owner_user_id}/{asset_id}.mp4"
        safe_filename = Path(str(original_filename or "generated-reel.mp4")).name or "generated-reel.mp4"
        metadata = {
            "properties": {
                "width": width_value,
                "height": height_value,
                "duration_sec": round(duration_value, 3),
            }
        }
        now = datetime.now(timezone.utc).isoformat()
        bucket = self._client.storage.from_("studio-media")
        uploaded = False
        row_created = False
        try:
            bucket.upload(
                storage_path,
                data,
                file_options={"content-type": "video/mp4", "upsert": "false"},
            )
            uploaded = True
            inserted = (
                self._client.table("studio_media_assets")
                .insert({
                    "id": asset_id,
                    "owner_user_id": owner_user_id,
                    "storage_path": storage_path,
                    "original_filename": safe_filename,
                    "media_type": "video",
                    "mime_type": "video/mp4",
                    "size_bytes": size_bytes,
                    "status": "ready",
                    "metadata": metadata,
                    "created_at": now,
                    "updated_at": now,
                })
                .select("id")
                .execute()
            )
            if len(getattr(inserted, "data", None) or []) != 1:
                raise RuntimeError("Generated media asset row was not created.")
            row_created = True
            return {
                "id": asset_id,
                "asset_id": asset_id,
                "owner_user_id": owner_user_id,
                "storage_path": storage_path,
                "original_filename": safe_filename,
                "media_type": "video",
                "mime_type": "video/mp4",
                "size_bytes": size_bytes,
                "status": "ready",
                "metadata": metadata,
            }
        except Exception:
            if row_created:
                try:
                    self._client.table("studio_media_assets").delete().eq("id", asset_id).eq("owner_user_id", owner_user_id).execute()
                except Exception:
                    pass
            if uploaded:
                try:
                    bucket.remove([storage_path])
                except Exception:
                    pass
            raise

    def delete_media_asset(
        self,
        owner_user_id: str,
        asset_id: str,
        *,
        storage_path: str | None = None,
    ) -> None:
        resolved_path = str(storage_path or "").strip()
        if not resolved_path:
            existing = self.get_media_asset(owner_user_id, asset_id)
            if existing and existing.get("storage_path"):
                resolved_path = str(existing["storage_path"])
            else:
                resolved_path = f"{owner_user_id}/{asset_id}.mp4"
        first_error: Exception | None = None
        try:
            (
                self._client.table("studio_media_assets")
                .delete()
                .eq("id", str(asset_id))
                .eq("owner_user_id", owner_user_id)
                .execute()
            )
        except Exception as error:
            first_error = error
        try:
            self._client.storage.from_("studio-media").remove([resolved_path])
        except Exception as error:
            if first_error is None:
                first_error = error
        if first_error is not None:
            raise first_error

    def get_media_asset(self, owner_user_id: str, asset_id: str) -> dict[str, Any] | None:
        result = (
            self._client.table("studio_media_assets")
            .select("id,owner_user_id,storage_path,original_filename,media_type,mime_type,size_bytes,status")
            .eq("owner_user_id", owner_user_id)
            .eq("id", asset_id)
            .limit(1)
            .execute()
        )
        rows = getattr(result, "data", None) or []
        return rows[0] if rows and isinstance(rows[0], dict) else None

    def download_media_asset(self, owner_user_id: str, asset_id: str) -> dict[str, Any]:
        asset = self.get_media_asset(owner_user_id, asset_id)
        if not asset or asset.get("status") != "ready":
            raise ValueError("A ready owner-scoped media asset is required.")
        size_bytes = asset.get("size_bytes")
        if type(size_bytes) is not int or not 0 < size_bytes <= MAX_MEDIA_BYTES:
            raise ValueError("Media asset size is outside the supported range.")
        content = self._client.storage.from_("studio-media").download(str(asset["storage_path"]))
        if not isinstance(content, bytes) or not content or len(content) != size_bytes:
            raise RuntimeError("Owner media download failed validation.")
        filename = Path(str(asset.get("original_filename") or "media.bin")).name
        return {
            "content": content,
            "filename": filename,
            "mime_type": str(asset.get("mime_type") or ""),
        }

    def create_signed_media_url(
        self, owner_user_id: str, asset_id: str, *, expires_in: int = 900
    ) -> str:
        if type(expires_in) is not int or not 60 <= expires_in <= 1800:
            raise ValueError("Signed media URL lifetime is outside the allowed range.")
        asset = self.get_media_asset(owner_user_id, asset_id)
        if not asset or asset.get("status") != "ready":
            raise ValueError("A ready owner-scoped media asset is required.")
        signed = self._client.storage.from_("studio-media").create_signed_url(
            str(asset["storage_path"]), expires_in
        )
        url = signed.get("signedURL") or signed.get("signedUrl")
        parsed = urlsplit(str(url or ""))
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise RuntimeError("Storage did not return a valid HTTPS signed URL.")
        return str(url)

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
            "decide_studio_approval_with_schedule_mode",
            {
                "p_owner_user_id": owner_user_id,
                "p_approval_id": approval_id,
                "p_decision": decision,
                "p_preflight_checked_at": checked_at.astimezone(timezone.utc).isoformat() if checked_at else None,
                "p_decision_note": decision_note,
            },
        ).execute()
        return _rpc_data(result)

    def auto_approve_studio_approval(
        self, owner_user_id: str, approval_id: str
    ) -> dict[str, Any]:
        result = self._client.rpc(
            "auto_approve_studio_approval",
            {"p_owner_user_id": owner_user_id, "p_approval_id": approval_id},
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
            .select("id,owner_user_id,target_key,enabled,execution_mode,approval_mode,require_approval,timezone,schedule_slots,next_run_at,last_run_at,last_run_status,last_error_code,last_job_id,updated_at")
            .eq("owner_user_id", owner_user_id)
            .order("target_key")
            .execute()
        )
        return [row for row in (getattr(result, "data", None) or []) if isinstance(row, dict)]

    def list_publish_jobs(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        result = (
            self._client.table("studio_publish_jobs")
            .select("id,owner_user_id,group_id,platform,target_key,status,attempts,max_attempts,scheduled_for,created_at,updated_at,completed_at,error_code,platform_post_url,execution_mode,draft_id,approval_id,locked_until,publish_started_at")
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
            and row.get("external_account_id") == APPROVED_META_ACCOUNT_IDS.get(row.get("platform"))
        ]

    def get_youtube_credentials(self, owner_user_id: str) -> list[dict[str, Any]]:
        result = (
            self._client.table("platform_connections")
            .select("id,platform,external_account_id,account_name,connection_status,access_token_ciphertext,refresh_token_ciphertext,token_expires_at,granted_scopes")
            .eq("owner_user_id", owner_user_id)
            .eq("platform", "youtube")
            .eq("connection_status", "connected")
            .limit(50)
            .execute()
        )
        return [row for row in (getattr(result, "data", None) or []) if isinstance(row, dict)]

    def update_youtube_credentials(
        self, owner_user_id: str, connection_id: str, *,
        access_token_ciphertext: str, token_expires_at: str,
    ) -> bool:
        result = (
            self._client.table("platform_connections")
            .update({
                "access_token_ciphertext": access_token_ciphertext,
                "token_expires_at": token_expires_at,
                "last_error_code": None,
            })
            .eq("id", connection_id)
            .eq("owner_user_id", owner_user_id)
            .eq("platform", "youtube")
            .eq("connection_status", "connected")
            .select("id")
            .execute()
        )
        return len(getattr(result, "data", None) or []) == 1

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
        platform_media_id: str | None = None,
        platform_post_url: str | None = None,
    ) -> bool:
        if result_status not in {"dry_run_completed", "completed", "uncertain", "failed_retryable", "failed_permanent"}:
            raise ValueError("Unsupported publish result status.")
        if error_code is not None and not re.fullmatch(r"[a-z0-9_.:-]{1,64}", error_code):
            raise ValueError("Invalid sanitized worker error code.")
        if platform_media_id is not None and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", platform_media_id):
            raise ValueError("Invalid platform media id.")
        if platform_post_url is not None:
            parsed = urlsplit(platform_post_url)
            if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or len(platform_post_url) > 2048:
                raise ValueError("Invalid platform post URL.")
        result = self._client.rpc(
            "finish_studio_publish_job",
            {
                "p_owner_user_id": owner_user_id,
                "p_job_id": job_id,
                "p_fencing_token": int(fencing_token),
                "p_status": result_status,
                "p_platform_media_id": platform_media_id,
                "p_platform_post_url": platform_post_url,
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

    def consume_scheduler_tick(self, tick_id: str) -> bool:
        """Accept a wake-up the database issued: true once per tick, and only while it is fresh."""
        result = self._client.rpc(
            "consume_studio_scheduler_tick", {"p_tick_id": str(UUID(str(tick_id)))}
        ).execute()
        return _rpc_data(result).get("value") is True

    def finish_scheduler_tick(self, tick_id: str, outcome: str, detail: dict[str, Any]) -> bool:
        if outcome not in SCHEDULER_TICK_OUTCOMES:
            raise ValueError("Unsupported scheduler tick outcome.")
        result = self._client.rpc(
            "finish_studio_scheduler_tick",
            {"p_tick_id": str(UUID(str(tick_id))), "p_outcome": outcome, "p_detail": detail},
        ).execute()
        return _rpc_data(result).get("value") is True


class InMemoryStudioRepository:
    """Thread-safe owner-scoped repository used only by deterministic unit tests."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._drafts: dict[tuple[str, str], dict[str, Any]] = {}
        self._approvals: dict[tuple[str, str], dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._schedules: dict[tuple[str, str], dict[str, Any]] = {}
        self._jobs: list[dict[str, Any]] = []
        self._media_assets: dict[tuple[str, str], dict[str, Any]] = {}
        self._media_blobs: dict[str, bytes] = {}
        self._content_history: list[dict[str, Any]] = []
        self._scheduler_ticks: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def issue_scheduler_tick(self, reason: str = "slot_due") -> str:
        """Stand in for the database's send_studio_scheduler_tick in tests."""
        with self._lock:
            tick_id = str(uuid4())
            self._scheduler_ticks[tick_id] = {
                "id": tick_id, "reason": reason, "created_at": self._now(),
                "received_at": None, "finished_at": None, "outcome": None, "detail": {},
            }
            return tick_id

    def consume_scheduler_tick(self, tick_id: str) -> bool:
        with self._lock:
            tick = self._scheduler_ticks.get(str(UUID(str(tick_id))))
            now = self._now()
            if (
                tick is None
                or tick["received_at"] is not None
                or (now - tick["created_at"]).total_seconds() > SCHEDULER_TICK_MAX_AGE_SECONDS
            ):
                return False
            tick["received_at"] = now
            return True

    def finish_scheduler_tick(self, tick_id: str, outcome: str, detail: dict[str, Any]) -> bool:
        if outcome not in SCHEDULER_TICK_OUTCOMES:
            raise ValueError("Unsupported scheduler tick outcome.")
        with self._lock:
            tick = self._scheduler_ticks.get(str(UUID(str(tick_id))))
            if tick is None or tick["received_at"] is None or tick["finished_at"] is not None:
                return False
            tick.update(finished_at=self._now(), outcome=outcome, detail=deepcopy(detail))
            return True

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

    def _live_schedule_valid(self, job: dict[str, Any]) -> bool:
        if job.get("execution_mode") != "live":
            return True
        owner = str(job.get("owner_user_id") or "")
        target = str(job.get("target_key") or "")
        schedule = self._schedules.get((owner, target))
        if (
            not schedule
            or schedule.get("enabled") is not True
            or schedule.get("execution_mode") != "live"
            or schedule.get("require_approval") is not True
        ):
            return False
        approval = self._approvals.get((owner, str(job.get("approval_id") or "")))
        if (
            not approval
            or approval.get("status") != "approved"
            or approval.get("draft_id") != job.get("draft_id")
            or approval.get("payload_fingerprint") != job.get("payload_fingerprint")
        ):
            return False
        required_event = "auto_approved" if schedule.get("approval_mode") == "auto" else "approval_approved"
        return any(
            event.get("owner_user_id") == owner
            and event.get("approval_id") == approval.get("id")
            and event.get("event_type") == required_event
            for event in self._events
        )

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
        job_mode = job.get("execution_mode")
        if job_mode not in {"dry_run", "live"} or payload.get("execution_mode") != job_mode:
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

    def upload_generated_media(
        self,
        owner_user_id: str,
        draft_id: str,
        local_path: str | Path,
        *,
        duration_sec: float,
        aspect_ratio: float,
    ) -> dict[str, Any]:
        path = Path(local_path)
        if not path.is_file() or path.suffix.lower() != ".mp4":
            raise ValueError("Generated media must be a local MP4 file.")
        data = path.read_bytes()
        if not 0 < len(data) <= MAX_MEDIA_BYTES or not has_valid_media_signature("video/mp4", data[:32]):
            raise ValueError("Generated media size or signature is invalid.")
        if not 3 <= float(duration_sec) <= 90 or abs(float(aspect_ratio) - (9 / 16)) > 0.01:
            raise ValueError("Generated reel dimensions or duration are invalid.")
        with self._lock:
            draft = self._drafts.get((owner_user_id, str(draft_id)))
            if not draft:
                raise ValueError("Generated draft was not found for this owner.")
            payload = StudioPostPayload.model_validate(draft.get("payload"))
            if "instagram" not in {item.value for item in payload.target_platforms}:
                raise ValueError("Generated reel draft does not target Instagram.")
            asset_id = str(uuid4())
            payload.media = payload.media.model_copy(update={
                "media_type": MediaType.VIDEO,
                "mime_type": "video/mp4",
                "size_mb": len(data) / (1024 * 1024),
                "duration_sec": float(duration_sec),
                "aspect_ratio": float(aspect_ratio),
                "has_public_url": False,
                "asset_id": UUID(asset_id),
            })
            saved = self.save_draft(
                owner_user_id,
                {**draft, "payload": payload.model_dump(mode="json"), "asset_url": None},
            )
            asset = {
                "id": asset_id,
                "owner_user_id": owner_user_id,
                "storage_path": f"{owner_user_id}/{asset_id}.mp4",
                "original_filename": "generated-reel.mp4",
                "media_type": "video",
                "mime_type": "video/mp4",
                "size_bytes": len(data),
                "status": "ready",
            }
            self._media_assets[(owner_user_id, asset_id)] = asset
            return {"asset_id": asset_id, "status": "ready", "size_bytes": len(data), "draft": saved}

    def upload_media_asset(
        self,
        owner_user_id: str,
        local_path: str | Path,
        *,
        original_filename: str = "generated-reel.mp4",
        duration_sec: float,
        width: int,
        height: int,
    ) -> dict[str, Any]:
        path = Path(local_path)
        if not path.is_file() or path.suffix.lower() != ".mp4":
            raise ValueError("Generated media must be a local MP4 file.")
        data = path.read_bytes()
        if not 0 < len(data) <= MAX_MEDIA_BYTES or not has_valid_media_signature("video/mp4", data[:32]):
            raise ValueError("Generated media size or signature is invalid.")
        duration_value = float(duration_sec)
        width_value = int(width)
        height_value = int(height)
        if not 3 <= duration_value <= 90 or width_value <= 0 or height_value <= 0:
            raise ValueError("Generated reel dimensions or duration are invalid.")
        asset_id = str(uuid4())
        storage_path = f"{owner_user_id}/{asset_id}.mp4"
        safe_filename = Path(str(original_filename or "generated-reel.mp4")).name or "generated-reel.mp4"
        metadata = {
            "properties": {
                "width": width_value,
                "height": height_value,
                "duration_sec": round(duration_value, 3),
            }
        }
        asset = {
            "id": asset_id,
            "asset_id": asset_id,
            "owner_user_id": owner_user_id,
            "storage_path": storage_path,
            "original_filename": safe_filename,
            "media_type": "video",
            "mime_type": "video/mp4",
            "size_bytes": len(data),
            "status": "ready",
            "metadata": metadata,
        }
        with self._lock:
            self._media_blobs[storage_path] = data
            self._media_assets[(owner_user_id, asset_id)] = asset
            return dict(asset)

    def delete_media_asset(
        self,
        owner_user_id: str,
        asset_id: str,
        *,
        storage_path: str | None = None,
    ) -> None:
        with self._lock:
            existing = self._media_assets.pop((owner_user_id, str(asset_id)), None)
            resolved_path = str(
                storage_path
                or (existing.get("storage_path") if isinstance(existing, dict) else "")
                or f"{owner_user_id}/{asset_id}.mp4"
            )
            self._media_blobs.pop(resolved_path, None)

    def get_media_asset(self, owner_user_id: str, asset_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._media_assets.get((owner_user_id, str(asset_id)))
            return dict(row) if row else None

    def create_signed_media_url(
        self, owner_user_id: str, asset_id: str, *, expires_in: int = 900
    ) -> str:
        if type(expires_in) is not int or not 60 <= expires_in <= 1800:
            raise ValueError("Signed media URL lifetime is outside the allowed range.")
        asset = self.get_media_asset(owner_user_id, asset_id)
        if not asset or asset.get("status") != "ready":
            raise ValueError("A ready owner-scoped media asset is required.")
        return f"https://signed.example.invalid/{asset_id}?expires_in={expires_in}"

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
                    target_schedule = self._schedules.get((owner_user_id, target_key), {})
                    job_execution_mode = (
                        target_schedule.get("execution_mode", "dry_run")
                        if target_schedule.get("enabled") is True
                        else "dry_run"
                    )
                    payload = {
                        "schema_version": 1,
                        "snapshot_source": "studio_approval",
                        "approval_id": approval_id,
                        "draft_id": approval["draft_id"],
                        "target_key": target_key,
                        "platform": platform,
                        "execution_mode": job_execution_mode,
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
                        "execution_mode": job_execution_mode,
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

    def auto_approve_studio_approval(
        self, owner_user_id: str, approval_id: str
    ) -> dict[str, Any]:
        with self._lock:
            approval = self._approvals.get((owner_user_id, approval_id))
            if not approval:
                raise ValueError("Approval does not exist for this owner.")
            if approval.get("status") != "pending":
                return {"status": approval.get("status"), "already_decided": True}
            platforms = set(approval.get("target_platforms") or [])
            if not platforms or not platforms.issubset({"facebook", "instagram"}):
                raise ValueError("Unsupported auto-approval platform.")
            for platform in platforms:
                target = "facebook_news_publish" if platform == "facebook" else "instagram_reels_publish"
                schedule = self._schedules.get((owner_user_id, target))
                if (
                    not schedule
                    or schedule.get("enabled") is not True
                    or schedule.get("approval_mode") != "auto"
                    or schedule.get("require_approval") is not True
                ):
                    return {"status": "manual_approval_required", "auto_approved": False}
            checked_at = datetime.fromisoformat(str(approval["preflight_checked_at"]))
            result = self.decide_approval(
                owner_user_id,
                approval_id,
                "approved",
                checked_at,
                decision_note="auto_approved",
            )
            self._event(
                owner_user_id,
                "auto_approved",
                draft_id=approval["draft_id"],
                approval_id=approval_id,
                metadata={"target_platforms": sorted(platforms)},
            )
            return {**result, "auto_approved": True}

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
        mode = str(args.get("p_execution_mode") or "dry_run")
        approval_mode = str(args.get("p_approval_mode") or "manual")
        if mode not in {"dry_run", "live"}:
            raise ValueError("Unsupported execution mode.")
        if approval_mode not in {"manual", "auto"}:
            raise ValueError("Unsupported approval mode.")
        if args.get("p_require_approval", True) is not True:
            raise ValueError("A recorded approval is required for every publication.")
        owner = str(args["p_owner_user_id"])
        target = str(args["p_target_key"])
        publish_targets = {"facebook_news_publish", "instagram_reels_publish"}
        if target not in {"facebook_news_generate", *publish_targets, "instagram_reels_generate"}:
            raise ValueError("Unsupported automation target.")
        if mode == "live" and target not in publish_targets:
            raise ValueError("Live automation is supported only for Facebook/Instagram publish targets.")
        if approval_mode == "auto" and target not in publish_targets:
            raise ValueError("Automatic approval is supported only for publish targets.")
        key = (owner, target)
        with self._lock:
            old = self._schedules.get(key, {})
            row = {
                "id": old.get("id", str(uuid4())),
                "owner_user_id": owner,
                "target_key": target,
                "enabled": bool(args.get("p_enabled")),
                "execution_mode": mode,
                "approval_mode": approval_mode,
                "require_approval": bool(args.get("p_require_approval", True)),
                "timezone": args.get("p_timezone", "Asia/Amman"),
                "schedule_slots": args.get("p_schedule_slots", []),
                "next_run_at": args.get("p_next_run_at"),
                "updated_at": self._now().isoformat(),
            }
            self._schedules[key] = row
            self._event(owner, "automation_schedule_saved", metadata={
                "target_key": target,
                "enabled": row["enabled"],
                "execution_mode": mode,
                "approval_mode": approval_mode,
            })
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
            target = str(schedule.get("target_key") or "")
            schedule_mode = schedule.get("execution_mode")
            approval_mode = schedule.get("approval_mode", "manual")
            if (
                schedule_mode not in {"dry_run", "live"}
                or schedule.get("require_approval") is not True
                or approval_mode not in {"manual", "auto"}
                or schedule.get("timezone") != "Asia/Amman"
                or (target in {"facebook_news_generate", "instagram_reels_generate"} and (schedule_mode != "dry_run" or approval_mode != "manual"))
                or (schedule_mode == "live" and target not in {"facebook_news_publish", "instagram_reels_publish"})
            ):
                raise ValueError("Unsupported owner-scoped schedule mode.")
            weekday = day.weekday()
            slot_enabled = any(
                isinstance(slot, dict)
                and slot.get("local_time") == local_time
                and weekday in (slot.get("weekdays") or [])
                for slot in (schedule.get("schedule_slots") or [])
            )
            if not slot_enabled:
                return {"status": "slot_not_enabled", "job_ids": []}
            # Same window as enqueue_scheduled_studio_job: up to 25 minutes early;
            # generation targets remain eligible through the end of the same Asia/Amman
            # local day while publish targets stay capped at 6 hours.
            now_dt = self._now()
            slot_age = (now_dt - canonical).total_seconds()
            if slot_age < -1500:
                return {"status": "outside_dispatch_window", "job_ids": []}
            if target in {"facebook_news_generate", "instagram_reels_generate"}:
                day_end = datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=amman).astimezone(timezone.utc)
                if now_dt >= day_end:
                    return {"status": "outside_dispatch_window", "job_ids": []}
            elif slot_age > 21600:
                return {"status": "outside_dispatch_window", "job_ids": []}

            if target in {"facebook_news_publish", "instagram_reels_publish"}:
                platform = "facebook" if target.startswith("facebook_") else "instagram"
                now_dt = self._now()
                ready = []
                for job in self._jobs:
                    if (
                        job.get("owner_user_id") != schedule["owner_user_id"]
                        or job.get("target_key") != target
                        or job.get("platform") != platform
                        or job.get("execution_mode") != schedule_mode
                        or job.get("status") not in {"queued", "failed_retryable"}
                        or job.get("attempts", 0) >= job.get("max_attempts", 5)
                        or not self._publish_snapshot_valid(job)
                        or not self._live_schedule_valid(job)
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
                    "execution_mode": schedule_mode,
                    "require_approval": True,
                },
                "status": "queued",
                "execution_mode": schedule_mode,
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
            if (
                not job
                or job.get("execution_mode") not in {"dry_run", "live"}
                or not self._live_schedule_valid(job)
            ):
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
                or not self._live_schedule_valid(job)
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
        platform_media_id: str | None = None,
        platform_post_url: str | None = None,
    ) -> bool:
        if result_status not in {"dry_run_completed", "completed", "uncertain", "failed_retryable", "failed_permanent"}:
            raise ValueError("Unsupported publish result status.")
        if error_code is not None and not re.fullmatch(r"[a-z0-9_.:-]{1,64}", error_code):
            raise ValueError("Invalid sanitized worker error code.")
        if platform_media_id is not None and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", platform_media_id):
            raise ValueError("Invalid platform media id.")
        if platform_post_url is not None:
            parsed = urlsplit(platform_post_url)
            if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or len(platform_post_url) > 2048:
                raise ValueError("Invalid platform post URL.")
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
            expected_success = "dry_run_completed" if job.get("execution_mode") == "dry_run" else "completed"
            if result_status in {"dry_run_completed", "completed"} and result_status != expected_success:
                raise ValueError("Publish result does not match the job execution mode.")
            now = self._now().isoformat()
            job.update(
                status=result_status,
                error_code=error_code,
                platform_media_id=platform_media_id,
                platform_post_url=platform_post_url,
                locked_until=None,
                completed_at=now if result_status in {"dry_run_completed", "completed", "failed_permanent", "uncertain"} else None,
                updated_at=now,
            )
            if result_status in {"dry_run_completed", "completed"} and job.get("approval_id"):
                approval_id = job["approval_id"]
                group_jobs = [
                    row for row in self._jobs
                    if row.get("owner_user_id") == owner_user_id
                    and row.get("approval_id") == approval_id
                ]
                if group_jobs and all(row.get("status") == expected_success for row in group_jobs):
                    approval = self._approvals.get((owner_user_id, approval_id))
                    if approval and approval.get("status") == "approved":
                        final_approval_status = "dry_run_completed" if expected_success == "dry_run_completed" else "completed"
                        approval.update(status=final_approval_status, completed_at=now)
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
                execution_mode = job.get("execution_mode", "dry_run")
                if execution_mode == "live":
                    # A live publish may have reached the remote platform before
                    # the worker lost its lease; never make it automatically retryable.
                    if job.get("status") != "publishing":
                        continue
                    job.update(
                        status="uncertain",
                        error_code="publish_lease_expired",
                        error_message=None,
                        locked_until=None,
                        completed_at=now.isoformat(),
                        updated_at=now.isoformat(),
                    )
                    changed += 1
                    continue
                if execution_mode != "dry_run":
                    continue
                attempts = int(job.get("attempts") or 0)
                max_attempts = int(job.get("max_attempts") or 5)
                exhausted = attempts >= max_attempts
                job.update(
                    status="failed_permanent" if exhausted else "failed_retryable",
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
