from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from control_api.schedule_timezone import next_local_run_for_slots


def _resolve_amman_timezone():
    try:
        return ZoneInfo("Asia/Amman")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=3))


AMMAN = _resolve_amman_timezone()
ALLOWED_TARGET_KEYS = frozenset({
    "facebook_news_generate",
    "facebook_news_publish",
    "instagram_reels_generate",
    "instagram_reels_publish",
    "youtube_video_publish",
})
GENERATION_TARGETS = frozenset({
    "facebook_news_generate",
    "instagram_reels_generate",
})
PUBLISH_TARGETS = frozenset({
    "facebook_news_publish",
    "instagram_reels_publish",
    "youtube_video_publish",
})
SUPPORTED_TARGETS = ALLOWED_TARGET_KEYS
ERROR_CODE_PATTERN = re.compile(r"^[a-z0-9_.:-]{1,64}$")

# GitHub delivers scheduled workflow runs late, often by hours, so a slot is not
# lost when no run lands right on it: the first run that arrives within the
# catch-up time, on the same local day, still handles it. Each slot is handled
# once per schedule (see _slot_pending).
DISPATCH_EARLY_SECONDS = 25 * 60
MAX_CATCH_UP_SECONDS = 6 * 60 * 60  # hard ceiling; enqueue_scheduled_studio_job enforces the same value
CATCH_UP_ENV = "HT_STUDIO_CATCH_UP_MINUTES"


def catch_up_seconds(raw_value: str | None = None) -> int:
    """How long after its time a missed slot is still run (25 minutes to 6 hours)."""
    raw = os.getenv(CATCH_UP_ENV, "") if raw_value is None else raw_value
    try:
        seconds = int(str(raw).strip()) * 60
    except (TypeError, ValueError):
        return MAX_CATCH_UP_SECONDS
    return max(DISPATCH_EARLY_SECONDS, min(MAX_CATCH_UP_SECONDS, seconds))


def _within_dispatch_window(delta_seconds: float, allow_manual_window_override: bool = False) -> bool:
    # delta_seconds is "now minus the slot's start".
    if allow_manual_window_override:
        return delta_seconds >= 0
    return -DISPATCH_EARLY_SECONDS <= delta_seconds <= catch_up_seconds()


def _within_target_dispatch_window(
    target: str,
    local: datetime,
    slot_start: datetime,
    *,
    allow_manual_window_override: bool = False,
    earliest_seconds: float | None = None,
) -> bool:
    delta_seconds = (local - slot_start).total_seconds()
    if allow_manual_window_override:
        return delta_seconds >= 0
    earliest = -DISPATCH_EARLY_SECONDS if earliest_seconds is None else earliest_seconds
    if delta_seconds < earliest:
        return False
    if target in GENERATION_TARGETS:
        return local.astimezone(AMMAN).date() == slot_start.astimezone(AMMAN).date()
    return delta_seconds <= catch_up_seconds()


def _aware_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _slot_pending(row: Mapping[str, object], slot_start: datetime) -> bool:
    """False once this schedule has handled the slot, or when the slot is older than
    the schedule's own next-run pointer (the schedule was saved after the slot passed)."""
    last_run = _aware_utc(row.get("last_run_at"))
    if last_run is not None and last_run >= slot_start:
        return False
    next_run = _aware_utc(row.get("next_run_at"))
    if next_run is not None and slot_start < next_run - timedelta(seconds=1):
        return False
    return True


class WorkerRepository(Protocol):
    def list_schedules(self, owner_user_id: str) -> list[dict]: ...
    def save_schedule(self, args: dict) -> dict: ...
    def list_publish_jobs(self, owner_user_id: str) -> list[dict]: ...
    def get_approval(self, owner_user_id: str, approval_id: str) -> dict | None: ...
    def enqueue_scheduled_job(self, schedule_id: str, run_date, local_time: str, scheduled_for) -> dict: ...
    def reconcile_stale_publish_jobs(self, owner_user_id: str) -> int: ...
    def claim_publish_job(self, owner_user_id: str, job_id: str) -> dict | None: ...
    def mark_publish_job_started(
        self, owner_user_id: str, job_id: str, fencing_token: int
    ) -> bool: ...
    def finish_publish_job(
        self,
        owner_user_id: str,
        job_id: str,
        fencing_token: int,
        status: str,
        *,
        error_code: str | None = None,
        platform_media_id: str | None = None,
        platform_post_url: str | None = None,
    ) -> bool: ...


class WorkerSafetyError(RuntimeError):
    def __init__(self, error_code: str) -> None:
        self.error_code = (
            error_code if ERROR_CODE_PATTERN.fullmatch(error_code or "")
            else "worker_safety_error"
        )
        super().__init__(self.error_code)


def get_allowed_owner_ids(raw_value: str | None = None) -> frozenset[str]:
    raw = os.getenv("HT_STUDIO_ALLOWED_USER_IDS", "") if raw_value is None else raw_value
    entries = [item.strip() for item in raw.split(",") if item.strip()]
    if not entries:
        raise WorkerSafetyError("owner_allowlist_missing")
    try:
        return frozenset(str(UUID(item)) for item in entries)
    except (ValueError, TypeError, AttributeError):
        raise WorkerSafetyError("owner_allowlist_invalid") from None


def validate_owner_id(
    owner_user_id: str, allowed_owner_ids: Sequence[str] | None = None
) -> str:
    try:
        normalized = str(UUID(str(owner_user_id)))
    except (ValueError, TypeError, AttributeError):
        raise WorkerSafetyError("invalid_owner_id") from None
    if allowed_owner_ids is not None:
        try:
            allowed = frozenset(str(UUID(item)) for item in allowed_owner_ids)
        except (ValueError, TypeError, AttributeError):
            raise WorkerSafetyError("owner_allowlist_invalid") from None
    else:
        allowed = get_allowed_owner_ids()
    if normalized not in allowed:
        raise WorkerSafetyError("owner_not_allowed")
    return normalized


def _due_schedules(
    schedule_rows: Sequence[Mapping[str, object]] | None,
    owner_user_id: str | None,
    local_time: str,
    weekday: int,
    target_key: str | None = None,
    execution_mode: str = "dry_run",
    pending_on: date | None = None,
    local_now: datetime | None = None,
    allow_manual_window_override: bool = False,
) -> dict[str, dict]:
    # Return only this owner's enabled schedules due in a stored slot. With
    # pending_on, schedules that already handled that day's slot are left out.
    if not owner_user_id or not isinstance(schedule_rows, Sequence):
        return {}
    matches: dict[str, dict] = {}
    for row in schedule_rows:
        if not isinstance(row, dict) or row.get("owner_user_id") != owner_user_id:
            continue
        target = row.get("target_key")
        if target not in ALLOWED_TARGET_KEYS:
            continue
        if target_key is not None and target != target_key:
            continue
        row_mode = row.get("execution_mode")
        mode_matches = (
            row_mode in {"dry_run", "live"}
            if execution_mode == "scheduled"
            else row_mode == execution_mode
        )
        if (
            row.get("enabled") is not True
            or not mode_matches
            or row.get("require_approval") is not True
            or row.get("timezone") != "Asia/Amman"
            or (row_mode == "live" and target not in PUBLISH_TARGETS)
            or row.get("approval_mode", "manual") not in {"manual", "auto"}
        ):
            continue
        slots = row.get("schedule_slots")
        if not isinstance(slots, list):
            continue
        due = any(
            isinstance(item, dict)
            and item.get("local_time") == local_time
            and isinstance(item.get("weekdays"), list)
            and weekday in item["weekdays"]
            for item in slots
        )
        if not due:
            continue
        slot_day = pending_on or (local_now.astimezone(AMMAN).date() if local_now is not None else None)
        if slot_day is not None:
            try:
                slot_start = datetime.combine(slot_day, time.fromisoformat(local_time), tzinfo=AMMAN)
            except (TypeError, ValueError):
                continue
            if local_now is not None and not _within_target_dispatch_window(
                str(target),
                local_now,
                slot_start,
                allow_manual_window_override=allow_manual_window_override,
            ):
                continue
            if pending_on is not None and not _slot_pending(row, slot_start):
                continue
        if target in matches:
            raise WorkerSafetyError("duplicate_schedule")
        matches[str(target)] = row
    return matches


def check_gate(
    *,
    schedule_rows: Sequence[Mapping[str, object]] | None = None,
    owner_user_id: str | None = None,
    allowed_owner_ids: Sequence[str] | None = None,
    now: datetime | None = None,
    slot: str | None = None,
    automation_enabled: bool = False,
    ffmpeg_available: bool | None = None,
    ffprobe_available: bool | None = None,
    target_key: str | None = None,
    allow_manual_window_override: bool = False,
    execution_mode: str = "dry_run",
) -> dict[str, object]:
    # The gate is driven exclusively by this owner's persisted schedule slots.
    current = now or datetime.now(AMMAN)
    if current.tzinfo is None:
        raise WorkerSafetyError("timezone_required")
    local = current.astimezone(AMMAN)
    if target_key is not None and target_key not in ALLOWED_TARGET_KEYS:
        raise WorkerSafetyError("unsupported_target")
    if execution_mode not in {"dry_run", "live", "scheduled"}:
        raise WorkerSafetyError("unsupported_execution_mode")
    if execution_mode == "live" and target_key is not None and target_key not in PUBLISH_TARGETS:
        raise WorkerSafetyError("live_publish_targets_only")
    if allow_manual_window_override and os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch":
        raise WorkerSafetyError("manual_override_workflow_dispatch_only")
    selected_slot = slot or local.strftime("%H:%M")
    try:
        parsed_slot = time.fromisoformat(selected_slot)
        if parsed_slot.strftime("%H:%M") != selected_slot:
            raise ValueError
        slot_start = datetime.combine(local.date(), parsed_slot, tzinfo=AMMAN)
        delta_seconds = (local - slot_start).total_seconds()
        if allow_manual_window_override:
            within_dispatch_window = delta_seconds >= 0
        elif target_key in PUBLISH_TARGETS:
            within_dispatch_window = _within_dispatch_window(delta_seconds)
        else:
            within_dispatch_window = delta_seconds >= -DISPATCH_EARLY_SECONDS
    except (TypeError, ValueError):
        within_dispatch_window = False
    owner_id = (
        validate_owner_id(owner_user_id, allowed_owner_ids)
        if owner_user_id is not None
        else None
    )
    due_schedules = (
        _due_schedules(
            schedule_rows, owner_id, selected_slot, local.weekday(), target_key,
            execution_mode=execution_mode,
            pending_on=None if allow_manual_window_override else local.date(),
            local_now=local,
            allow_manual_window_override=allow_manual_window_override,
        )
        if within_dispatch_window else {}
    )
    due_targets = list(due_schedules)
    has_ffmpeg = (
        bool(shutil.which("ffmpeg")) if ffmpeg_available is None
        else bool(ffmpeg_available)
    )
    has_ffprobe = (
        bool(shutil.which("ffprobe"))
        if ffprobe_available is None and ffmpeg_available is None
        else bool(ffmpeg_available) if ffprobe_available is None
        else bool(ffprobe_available)
    )
    needs_run = bool(automation_enabled and due_targets and within_dispatch_window)
    needs_ffmpeg = bool(
        needs_run
        and "instagram_reels_generate" in due_targets
        and not (has_ffmpeg and has_ffprobe)
    )
    return {
        "timezone": "Asia/Amman",
        "local_time": local.isoformat(),
        "slot": selected_slot,
        "targets": due_targets,
        "due_targets": due_targets,
        "needs_run": needs_run,
        "needs_ffmpeg": needs_ffmpeg,
        "ffmpeg_available": has_ffmpeg,
        "ffprobe_available": has_ffprobe,
        "automation_enabled": bool(automation_enabled),
        "execution_mode": execution_mode,
    }


def safe_error_code(error: BaseException) -> str:
    candidate = getattr(error, "error_code", None)
    if isinstance(candidate, str) and ERROR_CODE_PATTERN.fullmatch(candidate):
        return candidate
    return "worker_handler_error"


def run_targets_independently(
    slot: str,
    targets: Sequence[str],
    process_target: Callable[[str], object],
) -> list[dict[str, object]]:
    # A slot is a time value, not a member of a hard-coded timetable.
    try:
        parsed_slot = time.fromisoformat(slot)
        if parsed_slot.strftime("%H:%M") != slot:
            raise ValueError
    except (TypeError, ValueError):
        raise WorkerSafetyError("unsupported_schedule_slot") from None
    results: list[dict[str, object]] = []
    for target in targets:
        if target not in SUPPORTED_TARGETS:
            results.append({
                "target_key": str(target)[:64],
                "status": "skipped",
                "error_code": "unsupported_target",
            })
            continue
        try:
            process_target(target)
            results.append({
                "target_key": target,
                "status": "completed",
            })
        except Exception as error:
            results.append({
                "target_key": target,
                "status": "failed",
                "error_code": safe_error_code(error),
            })
    return results


def _finish_job(
    repository: WorkerRepository,
    owner_user_id: str,
    job_id: str,
    fencing_token: int,
    status: str,
    error_code: str | None = None,
    platform_media_id: str | None = None,
    platform_post_url: str | None = None,
) -> bool:
    try:
        finish_kwargs: dict[str, object] = {"error_code": error_code}
        if platform_media_id is not None:
            finish_kwargs["platform_media_id"] = platform_media_id
        if platform_post_url is not None:
            finish_kwargs["platform_post_url"] = platform_post_url
        return bool(repository.finish_publish_job(
            owner_user_id,
            job_id,
            fencing_token,
            status,
            **finish_kwargs,
        ))
    except Exception:
        return False

def _safe_handler_summary(result: Mapping[str, Any]) -> dict[str, object]:
    summary: dict[str, object] = {}
    generated_count = result.get("generated_count")
    if type(generated_count) is int and 0 <= generated_count <= 100:
        summary["generated_count"] = generated_count
    draft_ids = result.get("draft_ids")
    if isinstance(draft_ids, (list, tuple)) and len(draft_ids) <= 100:
        safe_ids = [
            item for item in draft_ids
            if isinstance(item, str) and 0 < len(item) <= 128
        ]
        summary["draft_ids"] = safe_ids
    raw_artifacts = result.get("artifacts")
    if isinstance(raw_artifacts, (list, tuple)) and len(raw_artifacts) <= 10:
        safe_artifacts: list[dict[str, object]] = []
        for artifact in raw_artifacts:
            if not isinstance(artifact, Mapping):
                continue
            item: dict[str, object] = {}
            for key in (
                "script_id",
                "script_source",
                "media_asset_id",
                "video_path",
                "manifest_path",
                "attribution_path",
                "video_codec",
                "audio_codec",
            ):
                value = artifact.get(key)
                if isinstance(value, str) and 0 < len(value) <= 2048:
                    item[key] = value
            for key in ("duration_sec", "width", "height", "size_bytes"):
                value = artifact.get(key)
                if type(value) in (int, float) and value >= 0:
                    item[key] = value
            fallback_count = artifact.get("fallback_scene_count")
            if type(fallback_count) is int and 0 <= fallback_count <= 100:
                item["fallback_scene_count"] = fallback_count
            fallback_types = artifact.get("fallback_types")
            if isinstance(fallback_types, (list, tuple)) and len(fallback_types) <= 20:
                safe_types = [
                    str(entry).strip()
                    for entry in fallback_types
                    if isinstance(entry, str) and 0 < len(entry.strip()) <= 128
                ]
                item["fallback_types"] = safe_types
            raw_wm_codes = artifact.get("wikimedia_error_codes")
            if isinstance(raw_wm_codes, (list, tuple)):
                safe_wm_codes: list[str] = []
                seen_wm: set[str] = set()
                for entry in raw_wm_codes:
                    if not isinstance(entry, str):
                        continue
                    code = entry.strip()
                    if (
                        0 < len(code) <= 128
                        and re.fullmatch(r"[A-Za-z0-9_.:-]+", code)
                        and code not in seen_wm
                    ):
                        seen_wm.add(code)
                        safe_wm_codes.append(code)
                        if len(safe_wm_codes) >= 10:
                            break
                item["wikimedia_error_codes"] = safe_wm_codes
            if item:
                safe_artifacts.append(item)
        summary["artifacts"] = safe_artifacts
    trend_error_code = result.get("trend_error_code")
    if (
        isinstance(trend_error_code, str)
        and 0 < len(trend_error_code) <= 128
        and re.fullmatch(r"[A-Za-z0-9_.:-]+", trend_error_code)
    ):
        summary["trend_error_code"] = trend_error_code
    raw_trend_codes = result.get("trend_error_codes")
    if isinstance(raw_trend_codes, (list, tuple)):
        safe_trend_codes: list[str] = []
        for entry in raw_trend_codes:
            if not isinstance(entry, str):
                continue
            code = entry.strip()
            if (
                0 < len(code) <= 128
                and re.fullmatch(r"[A-Za-z0-9_.:-]+", code)
                and code not in safe_trend_codes
            ):
                safe_trend_codes.append(code)
            if len(safe_trend_codes) >= 5:
                break
        if safe_trend_codes:
            summary["trend_error_codes"] = safe_trend_codes
    raw_post_codes = result.get("post_error_codes")
    if isinstance(raw_post_codes, (list, tuple)):
        safe_post_codes: list[str] = []
        for entry in raw_post_codes:
            if not isinstance(entry, str):
                continue
            code = entry.strip()
            if (
                0 < len(code) <= 128
                and re.fullmatch(r"[A-Za-z0-9_.:-]+", code)
                and code not in safe_post_codes
            ):
                safe_post_codes.append(code)
            if len(safe_post_codes) >= 5:
                break
        if safe_post_codes:
            summary["post_error_codes"] = safe_post_codes
    requested_count = result.get("requested_count")
    if type(requested_count) is int and 0 <= requested_count <= 100:
        summary["requested_count"] = requested_count
    trend_script_count = result.get("trend_script_count")
    if type(trend_script_count) is int and 0 <= trend_script_count <= 10:
        summary["trend_script_count"] = trend_script_count
    raw_radar_topics = result.get("radar_topics")
    if isinstance(raw_radar_topics, (list, tuple)):
        radar_titles: list[str] = []
        for entry in raw_radar_topics:
            title: str | None = None
            if isinstance(entry, str):
                title = entry.strip()
            elif isinstance(entry, Mapping):
                raw_title = entry.get("title") or entry.get("query")
                if isinstance(raw_title, str):
                    title = raw_title.strip()
            if title and len(title) <= 256:
                radar_titles.append(title)
            if len(radar_titles) >= 5:
                break
        if radar_titles:
            summary["radar_topics"] = radar_titles
    external_request_count = result.get("external_request_count")
    if type(external_request_count) is int and 0 <= external_request_count <= 100:
        summary["external_request_count"] = external_request_count
    remote_id = result.get("platform_media_id")
    if isinstance(remote_id, str) and 0 < len(remote_id) <= 256 and re.fullmatch(r"[A-Za-z0-9_.:-]+", remote_id):
        summary["platform_media_id"] = remote_id
    remote_url = result.get("platform_post_url")
    if isinstance(remote_url, str) and 0 < len(remote_url) <= 2048 and remote_url.startswith("https://"):
        summary["platform_post_url"] = remote_url
    return summary

def run_job(
    repository: WorkerRepository,
    owner_user_id: str,
    job_id: str,
    handlers: Mapping[str, Callable[[dict], Mapping[str, object]]],
    *,
    execution_mode: str = "dry_run",
    allowed_owner_ids: Sequence[str] | None = None,
    reconcile_before_claim: bool = True,
    schedule_rows: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, object]:
    """Claim and execute one owner-scoped job in DRY_RUN, LIVE, or scheduled mode."""
    if execution_mode not in {"dry_run", "live", "scheduled"}:
        raise WorkerSafetyError("unsupported_execution_mode")
    owner_id = validate_owner_id(owner_user_id, allowed_owner_ids)
    try:
        normalized_job_id = str(UUID(str(job_id)))
    except (ValueError, TypeError, AttributeError):
        raise WorkerSafetyError("invalid_job_id") from None

    if execution_mode == "live":
        # LIVE must be backed by the owner-scoped persisted job and its enabled
        # LIVE schedule before reconciliation or claim can mutate job state.
        try:
            listed_jobs = repository.list_publish_jobs(owner_id, limit=500)
            persisted_schedules = repository.list_schedules(owner_id)
        except Exception:
            raise WorkerSafetyError("live_execution_disabled") from None
        matching_jobs = [
            row for row in listed_jobs
            if isinstance(row, Mapping)
            and str(row.get("id") or row.get("job_id") or "") == normalized_job_id
            and str(row.get("owner_user_id") or "") == owner_id
            and row.get("execution_mode") == "live"
        ] if isinstance(listed_jobs, list) else []
        if len(matching_jobs) != 1 or not isinstance(persisted_schedules, list):
            raise WorkerSafetyError("live_execution_disabled")
        # Use the fresh owner-scoped persisted rows for downstream publisher gates;
        # never trust caller-supplied schedule snapshots for LIVE.
        schedule_rows = persisted_schedules
        live_target = str(matching_jobs[0].get("target_key") or "")
        matching_schedules = [
            row for row in persisted_schedules
            if isinstance(row, Mapping)
            and str(row.get("owner_user_id") or "") == owner_id
            and row.get("target_key") == live_target
        ]
        if (
            len(matching_schedules) != 1
            or matching_schedules[0].get("enabled") is not True
            or matching_schedules[0].get("require_approval") is not True
            or matching_schedules[0].get("execution_mode") != "live"
        ):
            raise WorkerSafetyError("live_execution_disabled")

    if reconcile_before_claim:
        try:
            repository.reconcile_stale_publish_jobs(owner_id)
        except Exception:
            return {"status": "failed", "job_id": normalized_job_id, "error_code": "reconcile_failed"}
    try:
        job = repository.claim_publish_job(owner_id, normalized_job_id)
    except Exception:
        return {"status": "failed", "job_id": normalized_job_id, "error_code": "claim_failed"}
    if not job:
        return {"status": "not_claimed", "job_id": normalized_job_id}

    target = str(job.get("target_key") or "")
    token = job.get("fencing_token")
    if str(job.get("owner_user_id") or "") != owner_id:
        return {"status": "rejected", "job_id": normalized_job_id, "error_code": "owner_mismatch"}
    if job.get("job_id") and str(job.get("job_id")) != normalized_job_id:
        return {"status": "rejected", "job_id": normalized_job_id, "error_code": "job_id_mismatch"}
    if not isinstance(token, int) or isinstance(token, bool) or token < 1:
        return {"status": "rejected", "job_id": normalized_job_id, "error_code": "invalid_fencing_token"}
    if target not in SUPPORTED_TARGETS:
        finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "unsupported_target")
        return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "unsupported_target"}

    expected_platform = ("facebook" if target.startswith("facebook_") else "youtube" if target == "youtube_video_publish" else "instagram")
    if job.get("platform") != expected_platform:
        finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "target_platform_mismatch")
        return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "target_platform_mismatch"}

    job_mode = job.get("execution_mode")
    if job_mode not in {"dry_run", "live"}:
        finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "execution_mode_invalid")
        return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "execution_mode_invalid"}
    if execution_mode != "scheduled" and job_mode != execution_mode:
        finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "execution_mode_mismatch")
        return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "execution_mode_mismatch"}
    if job_mode == "live" and target not in PUBLISH_TARGETS:
        finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "live_publish_targets_only")
        return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "live_publish_targets_only"}

    payload = job.get("payload")
    if not isinstance(payload, dict) or payload.get("target_key") != target or payload.get("execution_mode") != job_mode:
        finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "invalid_job_payload")
        return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "invalid_job_payload"}

    if schedule_rows is not None:
        matching = [
            row for row in schedule_rows
            if isinstance(row, Mapping)
            and str(row.get("owner_user_id") or "") == owner_id
            and row.get("target_key") == target
        ]
        if len(matching) != 1:
            finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "schedule_binding_invalid")
            return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "schedule_binding_invalid"}
        schedule = matching[0]
        if (
            schedule.get("enabled") is not True
            or schedule.get("require_approval") is not True
            or schedule.get("execution_mode") != job_mode
            or schedule.get("approval_mode", "manual") not in {"manual", "auto"}
        ):
            finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "schedule_mode_mismatch")
            return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "schedule_mode_mismatch"}

    handler = handlers.get(target)
    if handler is None:
        finished = _finish_job(repository, owner_id, normalized_job_id, token, "failed_permanent", "handler_unavailable")
        return {"status": "failed_permanent" if finished else "finish_rejected", "job_id": normalized_job_id, "error_code": "handler_unavailable"}

    try:
        started = repository.mark_publish_job_started(owner_id, normalized_job_id, token)
    except Exception:
        return {"status": "failed", "job_id": normalized_job_id, "error_code": "start_failed"}
    if not started:
        return {"status": "lease_lost", "job_id": normalized_job_id}

    job = dict(job)
    job["status"] = "publishing"
    handler_job = dict(job)
    if schedule_rows is not None:
        handler_job["_schedule_rows"] = [dict(row) for row in schedule_rows if isinstance(row, Mapping)]

    try:
        result = handler(handler_job)
    except Exception as error:
        safe_code = safe_error_code(error)
        uncertain = getattr(error, "uncertain", False) is True
        retryable = getattr(error, "retryable", None)
        if uncertain or (job_mode == "live" and retryable is None):
            failure_status = "uncertain"
        elif retryable is True:
            failure_status = "failed_retryable"
        elif retryable is False:
            failure_status = "failed_permanent"
        else:
            failure_status = "failed_retryable"
        finished = _finish_job(repository, owner_id, normalized_job_id, token, failure_status, safe_code)
        return {
            "status": failure_status if finished else "finish_rejected",
            "job_id": normalized_job_id,
            "error_code": safe_code,
        }

    if not isinstance(result, Mapping):
        result = {"status": "failed_permanent", "error_code": "invalid_handler_result"}

    requested_status = str(result.get("status") or "")
    expected_success = "dry_run_completed" if job_mode == "dry_run" else "completed"
    allowed_statuses = {expected_success, "failed_retryable", "failed_permanent", "uncertain"}
    if requested_status not in allowed_statuses:
        requested_status = "failed_permanent"
        error_code = "invalid_handler_result"
    else:
        error_code_value = result.get("error_code")
        error_code = (
            error_code_value if isinstance(error_code_value, str)
            and ERROR_CODE_PATTERN.fullmatch(error_code_value)
            else None
        )

    platform_media_id = result.get("platform_media_id")
    if not isinstance(platform_media_id, str):
        platform_media_id = None
    platform_post_url = result.get("platform_post_url")
    if not isinstance(platform_post_url, str):
        platform_post_url = None

    if job_mode == "dry_run" and (platform_media_id or platform_post_url):
        requested_status = "failed_permanent"
        error_code = "remote_result_blocked"
        platform_media_id = None
        platform_post_url = None
    elif requested_status == "failed_retryable" and (platform_media_id or platform_post_url):
        requested_status = "failed_permanent"
        error_code = "remote_result_retry_blocked"

    finished = _finish_job(
        repository,
        owner_id,
        normalized_job_id,
        token,
        requested_status,
        error_code,
        platform_media_id,
        platform_post_url,
    )
    response: dict[str, object] = {
        "status": requested_status if finished else "finish_rejected",
        "job_id": normalized_job_id,
        "target_key": target,
    }
    if error_code:
        response["error_code"] = error_code
    if finished:
        handler_summary = _safe_handler_summary(result)
        if handler_summary:
            response["handler_result"] = handler_summary
    return response

def run_slot(
    repository: WorkerRepository,
    owner_user_id: str,
    slot: str,
    run_date: date | str,
    scheduled_for: datetime | str,
    handlers: Mapping[str, Callable[[dict], Mapping[str, object]]],
    *,
    execution_mode: str = "dry_run",
    allowed_owner_ids: Sequence[str] | None = None,
    automation_enabled: bool = False,
    now: datetime | None = None,
    ffmpeg_available: bool | None = None,
    ffprobe_available: bool | None = None,
    target_key: str | None = None,
    allow_manual_window_override: bool = False,
) -> list[dict[str, object]]:
    # Enqueue only targets whose owner-scoped persisted slots are due.
    if execution_mode not in {"dry_run", "live", "scheduled"}:
        raise WorkerSafetyError("unsupported_execution_mode")
    if execution_mode == "live" and target_key is not None and target_key not in PUBLISH_TARGETS:
        raise WorkerSafetyError("live_publish_targets_only")
    if allow_manual_window_override and execution_mode != "dry_run":
        raise WorkerSafetyError("manual_live_override_not_supported")
    if not handlers:
        return [{"status": "no_op", "reason": "handlers_not_implemented"}]

    current = now or datetime.now(AMMAN)
    if current.tzinfo is None:
        raise WorkerSafetyError("timezone_required")
    local_now = current.astimezone(AMMAN)
    try:
        day = date.fromisoformat(run_date) if isinstance(run_date, str) else run_date
        local_slot = time.fromisoformat(slot)
        if local_slot.strftime("%H:%M") != slot:
            raise ValueError
        scheduled = (
            datetime.fromisoformat(scheduled_for.replace("Z", "+00:00"))
            if isinstance(scheduled_for, str)
            else scheduled_for
        )
        if not isinstance(day, date) or scheduled.tzinfo is None or day != local_now.date():
            raise ValueError
        expected_local = datetime.combine(day, local_slot, tzinfo=AMMAN)
        expected_utc = expected_local.astimezone(timezone.utc)
        if abs((scheduled.astimezone(timezone.utc) - expected_utc).total_seconds()) > 1:
            raise ValueError
        delta_seconds = (local_now - expected_local).total_seconds()
        if allow_manual_window_override:
            if os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch" or delta_seconds < 0:
                raise ValueError
        elif target_key in PUBLISH_TARGETS:
            if not _within_dispatch_window(delta_seconds):
                raise ValueError
        elif delta_seconds < -DISPATCH_EARLY_SECONDS:
            raise ValueError
    except (TypeError, ValueError):
        raise WorkerSafetyError("invalid_schedule_timestamp") from None

    owner_id = validate_owner_id(owner_user_id, allowed_owner_ids)
    try:
        schedule_rows = repository.list_schedules(owner_id)
    except Exception:
        return [{"status": "failed", "error_code": "schedule_read_failed"}]
    if not isinstance(schedule_rows, list):
        return [{"status": "failed", "error_code": "invalid_schedule_rows"}]

    try:
        gate = check_gate(
            schedule_rows=schedule_rows,
            owner_user_id=owner_id,
            allowed_owner_ids=(owner_id,),
            now=current,
            slot=slot,
            automation_enabled=automation_enabled,
            ffmpeg_available=ffmpeg_available,
            ffprobe_available=ffprobe_available,
            target_key=target_key,
            allow_manual_window_override=allow_manual_window_override,
            execution_mode=execution_mode,
        )
    except WorkerSafetyError as error:
        return [{"status": "failed", "error_code": error.error_code}]
    if not gate["needs_run"]:
        if not automation_enabled:
            reason = "automation_disabled"
        elif not gate["due_targets"]:
            reason = "schedule_not_due"
        else:
            reason = "outside_dispatch_window"
        return [{
            "status": "no_op",
            "reason": reason,
            "targets": gate["due_targets"],
        }]
    if gate["needs_ffmpeg"]:
        return [{
            "status": "blocked",
            "reason": "ffmpeg_required",
            "targets": gate["due_targets"],
            "needs_ffmpeg": True,
        }]

    try:
        schedules_by_target = _due_schedules(
            schedule_rows,
            owner_id,
            slot,
            day.weekday(),
            target_key,
            execution_mode=execution_mode,
            pending_on=None if allow_manual_window_override else day,
            local_now=local_now,
            allow_manual_window_override=allow_manual_window_override,
        )
    except WorkerSafetyError as error:
        return [{"status": "failed", "error_code": error.error_code}]

    try:
        repository.reconcile_stale_publish_jobs(owner_id)
    except Exception:
        return [{"status": "failed", "error_code": "reconcile_failed"}]

    results: list[dict[str, object]] = []
    for target in gate["due_targets"]:
        schedule = schedules_by_target.get(target)
        if not schedule:
            results.append({
                "target_key": target,
                "status": "skipped",
                "error_code": "schedule_not_enabled",
            })
            continue
        schedule_id = str(schedule.get("id") or "")
        if not schedule_id:
            results.append({
                "target_key": target,
                "status": "failed",
                "error_code": "schedule_id_missing",
            })
            continue
        try:
            enqueued = repository.enqueue_scheduled_job(
                schedule_id, day, slot, scheduled
            )
            if not isinstance(enqueued, Mapping):
                results.append({
                    "target_key": target,
                    "status": "failed",
                    "error_code": "invalid_enqueue_result",
                })
                continue
            enqueue_status = str(enqueued.get("status") or "unknown")
            if enqueue_status not in {"disabled", "slot_not_enabled", "outside_dispatch_window", "disabled_or_changed"}:
                try:
                    next_run = next_local_run_for_slots(
                        schedule.get("schedule_slots") or [],
                        schedule.get("timezone") or "Asia/Amman",
                        now=current,
                    )
                    save_schedule = getattr(repository, "save_schedule", None)
                    if callable(save_schedule):
                        save_schedule({
                            "p_owner_user_id": owner_id,
                            "p_target_key": target,
                            "p_enabled": schedule.get("enabled") is True,
                            "p_execution_mode": schedule.get("execution_mode") or "dry_run",
                            "p_approval_mode": schedule.get("approval_mode") or "manual",
                            "p_require_approval": schedule.get("require_approval") is True,
                            "p_timezone": schedule.get("timezone") or "Asia/Amman",
                            "p_schedule_slots": schedule.get("schedule_slots") or [],
                            "p_next_run_at": next_run.isoformat(),
                        })
                except Exception:
                    results.append({
                        "target_key": target,
                        "status": "warning",
                        "error_code": "schedule_next_run_update_failed",
                    })
            job_ids = enqueued.get("job_ids")
            if not isinstance(job_ids, list):
                job_id = enqueued.get("job_id")
                job_ids = [job_id] if job_id else []
            if not job_ids:
                results.append({
                    "target_key": target,
                    "status": enqueue_status,
                    "job_ids": [],
                })
                continue
            for job_id in job_ids:
                result = run_job(
                    repository,
                    owner_id,
                    str(job_id),
                    handlers,
                    execution_mode=execution_mode,
                    allowed_owner_ids=(owner_id,),
                    reconcile_before_claim=False,
                    schedule_rows=schedule_rows,
                )
                results.append({"target_key": target, **result})
        except Exception as error:
            results.append({
                "target_key": target,
                "status": "failed",
                "error_code": safe_error_code(error),
            })
    return results


def _candidate_due_slots(
    schedule_rows: Sequence[Mapping[str, object]],
    owner_user_id: str,
    now: datetime,
    target_key: str | None,
    allow_manual_window_override: bool,
    publish_only: bool = False,
    execution_mode: str = "dry_run",
) -> list[str]:
    local = now.astimezone(AMMAN)
    slots: set[str] = set()
    for row in schedule_rows:
        if not isinstance(row, Mapping) or row.get("owner_user_id") != owner_user_id:
            continue
        target = row.get("target_key")
        if target not in ALLOWED_TARGET_KEYS:
            continue
        if target_key is not None and target != target_key:
            continue
        if publish_only and target not in PUBLISH_TARGETS:
            continue
        row_mode = row.get("execution_mode")
        mode_matches = (
            row_mode in {"dry_run", "live"}
            if execution_mode == "scheduled"
            else row_mode == execution_mode
        )
        if (
            row.get("enabled") is not True
            or not mode_matches
            or row.get("require_approval") is not True
            or row.get("timezone") != "Asia/Amman"
            or (row_mode == "live" and target not in PUBLISH_TARGETS)
            or row.get("approval_mode", "manual") not in {"manual", "auto"}
        ):
            continue
        raw_slots = row.get("schedule_slots")
        if not isinstance(raw_slots, list):
            continue
        next_run_raw = row.get("next_run_at")
        has_pointer = isinstance(next_run_raw, str) and bool(next_run_raw.strip())
        if has_pointer and not allow_manual_window_override and _aware_utc(next_run_raw) is None:
            continue
        # A schedule with a stored next-run pointer never starts a slot early; only
        # rows without one keep the tolerance for scheduler jitter.
        earliest = 0 if has_pointer else -DISPATCH_EARLY_SECONDS
        latest: tuple[datetime, str] | None = None
        for item in raw_slots:
            if not isinstance(item, Mapping):
                continue
            local_time = item.get("local_time")
            weekdays = item.get("weekdays")
            if not isinstance(local_time, str) or not isinstance(weekdays, list):
                continue
            if local.weekday() not in weekdays:
                continue
            try:
                parsed = time.fromisoformat(local_time)
                if parsed.strftime("%H:%M") != local_time:
                    continue
            except ValueError:
                continue
            slot_start = datetime.combine(local.date(), parsed, tzinfo=AMMAN)
            delta_seconds = (local - slot_start).total_seconds()
            if allow_manual_window_override:
                if delta_seconds >= 0:
                    slots.add(local_time)
                continue
            if not _within_target_dispatch_window(
                str(target),
                local,
                slot_start,
                earliest_seconds=earliest,
            ):
                continue
            if not _slot_pending(row, slot_start):
                continue
            if latest is None or slot_start > latest[0]:
                latest = (slot_start, local_time)
        # Several missed slots of one schedule are caught up once, by the latest one.
        if latest is not None:
            slots.add(latest[1])
    return sorted(slots, key=lambda value: time.fromisoformat(value))


def check_due_gate(
    repository: WorkerRepository,
    owner_user_id: str,
    *,
    target_key: str = "all_due",
    allow_manual_window_override: bool = False,
    allowed_owner_ids: Sequence[str] | None = None,
    now: datetime | None = None,
    ffmpeg_available: bool | None = None,
    ffprobe_available: bool | None = None,
    execution_mode: str = "dry_run",
) -> dict[str, object]:
    if execution_mode not in {"dry_run", "live", "scheduled"}:
        raise WorkerSafetyError("unsupported_execution_mode")
    if execution_mode == "live" and target_key != "all_due" and target_key not in PUBLISH_TARGETS:
        raise WorkerSafetyError("live_publish_targets_only")
    if allow_manual_window_override and execution_mode != "dry_run":
        raise WorkerSafetyError("manual_live_override_not_supported")
    if target_key != "all_due" and target_key not in ALLOWED_TARGET_KEYS:
        raise WorkerSafetyError("unsupported_target")
    if allow_manual_window_override and os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch":
        raise WorkerSafetyError("manual_override_workflow_dispatch_only")
    if allow_manual_window_override and target_key != "all_due" and target_key not in PUBLISH_TARGETS:
        raise WorkerSafetyError("manual_override_publish_only")
    owner_id = validate_owner_id(owner_user_id, allowed_owner_ids)
    current = now or datetime.now(AMMAN)
    if current.tzinfo is None:
        raise WorkerSafetyError("timezone_required")
    try:
        schedule_rows = repository.list_schedules(owner_id)
    except Exception:
        raise WorkerSafetyError("schedule_read_failed") from None
    if not isinstance(schedule_rows, list):
        raise WorkerSafetyError("invalid_schedule_rows")

    target_filter = None if target_key == "all_due" else target_key
    due_slots = _candidate_due_slots(
        schedule_rows,
        owner_id,
        current,
        target_filter,
        allow_manual_window_override,
        publish_only=allow_manual_window_override,
        execution_mode=execution_mode,
    )
    due_targets: set[str] = set()
    selected_slots: list[str] = []
    for slot_value in due_slots:
        gate = check_gate(
            schedule_rows=schedule_rows,
            owner_user_id=owner_id,
            allowed_owner_ids=(owner_id,),
            now=current,
            slot=slot_value,
            automation_enabled=True,
            ffmpeg_available=ffmpeg_available,
            ffprobe_available=ffprobe_available,
            target_key=target_filter,
            allow_manual_window_override=allow_manual_window_override,
            execution_mode=execution_mode,
        )
        gate_targets = {
            str(item) for item in gate["due_targets"]
            if not allow_manual_window_override or str(item) in PUBLISH_TARGETS
        }
        if gate["needs_run"] and gate_targets:
            selected_slots.append(slot_value)
            due_targets.update(gate_targets)

    has_ffmpeg = bool(shutil.which("ffmpeg")) if ffmpeg_available is None else bool(ffmpeg_available)
    has_ffprobe = (
        bool(shutil.which("ffprobe"))
        if ffprobe_available is None and ffmpeg_available is None
        else has_ffmpeg if ffprobe_available is None
        else bool(ffprobe_available)
    )
    needs_run = bool(selected_slots and due_targets)
    needs_ffmpeg = bool(
        needs_run
        and "instagram_reels_generate" in due_targets
        and not (has_ffmpeg and has_ffprobe)
    )
    local = current.astimezone(AMMAN)
    return {
        "status": "ready" if needs_run else "no_op",
        "timezone": "Asia/Amman",
        "local_time": local.isoformat(),
        "target_key": target_key,
        "due_slots": selected_slots,
        "due_targets": sorted(due_targets),
        "needs_run": needs_run,
        "needs_ffmpeg": needs_ffmpeg,
        "ffmpeg_available": has_ffmpeg,
        "ffprobe_available": has_ffprobe,
        "allow_manual_window_override": bool(allow_manual_window_override),
        "execution_mode": execution_mode,
    }


def _run_manual_publish_override(
    repository: WorkerRepository,
    owner_user_id: str,
    handlers: Mapping[str, Callable[[dict], Mapping[str, object]]],
    *,
    target_key: str,
    due_targets: Sequence[str],
    now: datetime,
    allowed_owner_ids: Sequence[str] | None = None,
) -> list[dict[str, object]]:
    if os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch":
        raise WorkerSafetyError("manual_override_workflow_dispatch_only")
    if target_key != "all_due" and target_key not in PUBLISH_TARGETS:
        raise WorkerSafetyError("manual_override_publish_only")
    owner_id = validate_owner_id(owner_user_id, allowed_owner_ids)
    local_now = now.astimezone(AMMAN)
    try:
        schedule_rows = repository.list_schedules(owner_id)
        jobs = repository.list_publish_jobs(owner_id)
    except Exception:
        return [{"status": "failed", "error_code": "manual_override_read_failed"}]
    if not isinstance(schedule_rows, list) or not isinstance(jobs, list):
        return [{"status": "failed", "error_code": "manual_override_data_invalid"}]

    allowed_targets = set(due_targets).intersection(PUBLISH_TARGETS)
    if target_key != "all_due":
        allowed_targets.intersection_update({target_key})
    allowed_slots: dict[str, set[tuple[str, int]]] = {}
    for row in schedule_rows:
        if not isinstance(row, Mapping) or row.get("owner_user_id") != owner_id:
            continue
        target = row.get("target_key")
        if target not in allowed_targets:
            continue
        if (
            row.get("enabled") is not True
            or row.get("execution_mode") != "dry_run"
            or row.get("require_approval") is not True
            or row.get("timezone") != "Asia/Amman"
        ):
            continue
        raw_slots = row.get("schedule_slots")
        if not isinstance(raw_slots, list):
            continue
        for item in raw_slots:
            if not isinstance(item, Mapping):
                continue
            local_time = item.get("local_time")
            weekdays = item.get("weekdays")
            if not isinstance(local_time, str) or not isinstance(weekdays, list):
                continue
            try:
                parsed = time.fromisoformat(local_time)
                if parsed.strftime("%H:%M") != local_time:
                    continue
            except ValueError:
                continue
            for weekday in weekdays:
                if isinstance(weekday, int) and 0 <= weekday <= 6:
                    allowed_slots.setdefault(str(target), set()).add((local_time, weekday))

    eligible: list[tuple[str, dict]] = []
    for job in jobs:
        if not isinstance(job, Mapping):
            continue
        target = job.get("target_key")
        if target not in allowed_targets or target not in PUBLISH_TARGETS:
            continue
        if str(job.get("owner_user_id") or "") != owner_id:
            continue
        if job.get("status") not in {"queued", "failed_retryable"}:
            continue
        if job.get("execution_mode") != "dry_run" or not job.get("approval_id"):
            continue
        if job.get("owner_user_id") is not None and str(job.get("owner_user_id")) != owner_id:
            continue
        expected_platform = (
            "facebook" if target == "facebook_news_publish" else "youtube" if target == "youtube_video_publish" else "instagram"
        )
        if job.get("platform") != expected_platform:
            continue
        try:
            approval = repository.get_approval(owner_id, str(job["approval_id"]))
        except Exception:
            return [{"status": "failed", "error_code": "approval_read_failed"}]
        if (
            not isinstance(approval, Mapping)
            or approval.get("status") != "approved"
            or str(approval.get("id") or "") != str(job.get("approval_id") or "")
            or str(approval.get("draft_id") or "") != str(job.get("draft_id") or "")
            or expected_platform not in (approval.get("target_platforms") or [])
            or not isinstance(approval.get("payload_fingerprint"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", str(approval.get("payload_fingerprint")))
            or not isinstance(approval.get("preflight_idempotency_key"), str)
            or not approval.get("preflight_idempotency_key")
        ):
            continue
        raw_scheduled = job.get("scheduled_for")
        try:
            scheduled = (
                datetime.fromisoformat(raw_scheduled.replace("Z", "+00:00"))
                if isinstance(raw_scheduled, str)
                else raw_scheduled
            )
            if not isinstance(scheduled, datetime) or scheduled.tzinfo is None:
                continue
        except (TypeError, ValueError):
            continue
        raw_approval_scheduled = approval.get("scheduled_for")
        try:
            approval_scheduled = (
                datetime.fromisoformat(raw_approval_scheduled.replace("Z", "+00:00"))
                if isinstance(raw_approval_scheduled, str)
                else raw_approval_scheduled
            )
            if (
                not isinstance(approval_scheduled, datetime)
                or approval_scheduled.tzinfo is None
                or approval_scheduled.astimezone(timezone.utc)
                != scheduled.astimezone(timezone.utc)
            ):
                continue
        except (TypeError, ValueError):
            continue
        if scheduled.astimezone(timezone.utc) > now.astimezone(timezone.utc):
            continue
        local_scheduled = scheduled.astimezone(AMMAN)
        if (
            local_scheduled.date() != local_now.date()
            or local_scheduled.second != 0
            or local_scheduled.microsecond != 0
        ):
            continue
        slot_key = (local_scheduled.strftime("%H:%M"), local_scheduled.weekday())
        if slot_key not in allowed_slots.get(str(target), set()):
            continue
        raw_next_attempt = job.get("next_attempt_at")
        if raw_next_attempt:
            try:
                next_attempt = (
                    datetime.fromisoformat(raw_next_attempt.replace("Z", "+00:00"))
                    if isinstance(raw_next_attempt, str)
                    else raw_next_attempt
                )
                if not isinstance(next_attempt, datetime) or next_attempt.tzinfo is None:
                    continue
                if next_attempt.astimezone(timezone.utc) > now.astimezone(timezone.utc):
                    continue
            except (TypeError, ValueError):
                continue
        job_id = str(job.get("id") or job.get("job_id") or "")
        if job_id:
            eligible.append((job_id, dict(job)))

    if not eligible:
        return [{"status": "no_op", "reason": "no_approved_publish_jobs"}]
    results: list[dict[str, object]] = []
    for job_id, _job in eligible:
        results.append(run_job(
            repository,
            owner_id,
            job_id,
            handlers,
            allowed_owner_ids=(owner_id,),
            reconcile_before_claim=False,
            schedule_rows=schedule_rows,
        ))
    return results


def run_due_targets(
    repository: WorkerRepository,
    owner_user_id: str,
    handlers: Mapping[str, Callable[[dict], Mapping[str, object]]],
    *,
    target_key: str = "all_due",
    allow_manual_window_override: bool = False,
    allowed_owner_ids: Sequence[str] | None = None,
    now: datetime | None = None,
    gate: Mapping[str, object] | None = None,
    execution_mode: str = "dry_run",
) -> list[dict[str, object]]:
    if execution_mode not in {"dry_run", "live", "scheduled"}:
        raise WorkerSafetyError("unsupported_execution_mode")
    if allow_manual_window_override and execution_mode != "dry_run":
        raise WorkerSafetyError("manual_live_override_not_supported")
    current = now or datetime.now(AMMAN)
    selected_gate = gate or check_due_gate(
        repository,
        owner_user_id,
        target_key=target_key,
        allow_manual_window_override=allow_manual_window_override,
        allowed_owner_ids=allowed_owner_ids,
        now=current,
        execution_mode=execution_mode,
    )
    if not selected_gate.get("needs_run"):
        return [{"status": "no_op", "reason": "no_due_schedule"}]
    if selected_gate.get("needs_ffmpeg"):
        return [{
            "status": "blocked",
            "reason": "ffmpeg_required",
            "error_code": "ffmpeg_required",
        }]
    owner_id = validate_owner_id(owner_user_id, allowed_owner_ids)
    if allow_manual_window_override:
        return _run_manual_publish_override(
            repository,
            owner_id,
            handlers,
            target_key=target_key,
            due_targets=selected_gate.get("due_targets", []),
            now=current,
            allowed_owner_ids=(owner_id,),
        )
    target_filter = None if target_key == "all_due" else target_key
    local = current.astimezone(AMMAN)
    results: list[dict[str, object]] = []
    for slot_value in selected_gate.get("due_slots", []):
        scheduled = datetime.combine(
            local.date(), time.fromisoformat(str(slot_value)), tzinfo=AMMAN
        )
        results.extend(run_slot(
            repository,
            owner_id,
            str(slot_value),
            local.date(),
            scheduled,
            handlers,
            execution_mode=execution_mode,
            allowed_owner_ids=(owner_id,),
            automation_enabled=True,
            now=current,
            target_key=target_filter,
            allow_manual_window_override=allow_manual_window_override,
        ))
    return results


FAILED_RESULT_STATUSES = frozenset({
    "failed", "failed_retryable", "failed_permanent", "uncertain", "blocked",
    "rejected", "lease_lost", "finish_rejected",
})
NOOP_RESULT_STATUSES = frozenset({
    "no_op", "outside_dispatch_window", "skipped_waiting_approval",
    "slot_not_enabled", "disabled",
})
_PUBLIC_RESULT_KEYS = ("target_key", "status", "reason", "error_code", "job_id")


def overall_status(results: Sequence[Mapping[str, object]]) -> str:
    """One status for a whole run: failed if any result failed, no_op if nothing ran."""
    if any(item.get("status") in FAILED_RESULT_STATUSES for item in results):
        return "failed"
    if results and all(item.get("status") in NOOP_RESULT_STATUSES for item in results):
        return "no_op"
    return "completed"


def run_scheduled_publish_slots(
    repository: WorkerRepository,
    owner_ids: Sequence[str] | None = None,
    *,
    now: datetime | None = None,
    handlers_factory: Callable[
        [WorkerRepository, str, Sequence[str]], Mapping[str, Callable[[dict], Mapping[str, object]]]
    ] | None = None,
) -> dict[str, object]:
    """Run every due publish slot once, exactly as a timer-delivered run would.

    The control API calls this when the database wakes it at a slot's time, so a slot
    no longer waits for GitHub's timer. Publish targets only: generation needs Gemini
    and FFmpeg and stays with the scheduled workflow. Both paths may overlap safely;
    a slot is enqueued once and a job is claimed under a lease. Owners default to the
    HT_STUDIO_ALLOWED_USER_IDS allowlist.
    """
    allowed = _owners_from_environment() if owner_ids is None else list(owner_ids)
    owners = [validate_owner_id(owner_id, allowed) for owner_id in allowed]
    if not owners:
        raise WorkerSafetyError("owner_allowlist_missing")
    current = now or datetime.now(AMMAN)
    if current.tzinfo is None:
        raise WorkerSafetyError("timezone_required")
    build_handlers = handlers_factory or _build_runtime_handlers
    results: list[dict[str, object]] = []
    for owner_id in owners:
        for target in sorted(PUBLISH_TARGETS):
            gate = check_due_gate(
                repository,
                owner_id,
                target_key=target,
                allowed_owner_ids=owners,
                now=current,
                execution_mode="scheduled",
            )
            if not gate["needs_run"]:
                continue
            handlers = build_handlers(repository, owner_id, gate["due_targets"])
            results.extend(run_due_targets(
                repository,
                owner_id,
                handlers,
                target_key=target,
                allowed_owner_ids=owners,
                now=current,
                gate=gate,
                execution_mode="scheduled",
            ))
    return {
        "status": overall_status(results) if results else "no_op",
        "execution_mode": "scheduled",
        "local_time": current.astimezone(AMMAN).isoformat(),
        "results": [
            {key: item[key] for key in _PUBLIC_RESULT_KEYS if item.get(key) is not None}
            for item in results
        ],
    }


def _owners_from_environment() -> list[str]:
    owners = sorted(get_allowed_owner_ids())
    if not owners:
        raise WorkerSafetyError("owner_allowlist_missing")
    return owners


def _create_repository_from_environment() -> WorkerRepository:
    supabase_url = os.getenv("SUPABASE_URL", "").strip()
    service_key = (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        or os.getenv("SUPABASE_SERVICE_KEY", "").strip()
    )
    if not supabase_url or not service_key:
        raise WorkerSafetyError("runtime_configuration_missing")
    try:
        from supabase import create_client
        from control_api.studio_repository import SupabaseStudioRepository
        return SupabaseStudioRepository(create_client(supabase_url, service_key))
    except Exception:
        raise WorkerSafetyError("supabase_client_unavailable") from None


def _build_runtime_handlers(
    repository: WorkerRepository,
    owner_user_id: str,
    due_targets: Sequence[str],
) -> dict[str, Callable[[dict], Mapping[str, object]]]:
    handlers: dict[str, Callable[[dict], Mapping[str, object]]] = {}
    if any(target in GENERATION_TARGETS for target in due_targets):
        if not os.getenv("GEMINI_API_KEY", "").strip():
            raise WorkerSafetyError("gemini_configuration_missing")
    if any(target.endswith("_publish") for target in due_targets):
        if not os.getenv("TOKEN_ENCRYPTION_KEY", "").strip():
            raise WorkerSafetyError("token_vault_not_configured")
    if any(target in GENERATION_TARGETS for target in due_targets):
        from workers.generators.factory import build_generation_handlers
        handlers.update(build_generation_handlers(repository, owner_user_id))
    if any(target.endswith("_publish") for target in due_targets):
        from workers.publishers.factory import build_publish_handlers
        handlers.update(build_publish_handlers(
            repository, owner_user_id, allowed_owner_ids=(owner_user_id,)
        ))
    return handlers


def _json_output(value: Mapping[str, object]) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def main(
    argv: Sequence[str] | None = None,
    *,
    repository_factory: Callable[[], WorkerRepository] | None = None,
    handlers_factory: Callable[
        [WorkerRepository, str, Sequence[str]], Mapping[str, Callable[[dict], Mapping[str, object]]]
    ] | None = None,
    now: datetime | None = None,
) -> int:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.WARNING,
            format="%(levelname)s %(name)s: %(message)s",
        )
    parser = argparse.ArgumentParser(description="HT STUDIO scheduled and controlled publish worker")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check-env", action="store_true")
    action.add_argument("--check-gate", action="store_true")
    action.add_argument("--run", action="store_true")
    parser.add_argument(
        "--mode",
        "--execution-mode",
        dest="mode",
        choices=("dry_run", "live", "scheduled"),
        default="dry_run",
    )
    parser.add_argument(
        "--target-key",
        choices=("all_due", *sorted(ALLOWED_TARGET_KEYS)),
        default="all_due",
    )
    parser.add_argument("--slot", help=argparse.SUPPRESS)
    parser.add_argument("--allow-manual-window-override", action="store_true")
    args = parser.parse_args(argv)

    event_name = os.getenv("GITHUB_EVENT_NAME", "")
    if args.mode == "scheduled" and event_name != "schedule":
        _json_output({"status": "blocked", "error_code": "scheduled_mode_requires_schedule_event"})
        return 2
    if args.mode == "live" and event_name != "workflow_dispatch":
        _json_output({"status": "blocked", "error_code": "live_mode_requires_manual_dispatch"})
        return 2
    if args.mode == "dry_run" and event_name == "schedule":
        _json_output({"status": "blocked", "error_code": "schedule_event_requires_scheduled_mode"})
        return 2
    if (
        args.allow_manual_window_override
        and os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
    ):
        _json_output({
            "status": "blocked",
            "error_code": "manual_override_workflow_dispatch_only",
        })
        return 2
    if args.check_env:
        from workers.readiness import check_environment
        readiness = check_environment()
        _json_output(readiness)
        return 0 if readiness["ok"] else 2
    if not args.check_gate and not args.run:
        _json_output({
            "status": "no_op",
            "execution_mode": args.mode,
            "reason": "workflow_dispatch_check_or_run_required",
        })
        return 0
    # Backward-compatible, read-only diagnostic path; the workflow uses the owner-scoped gate below.
    if args.check_gate and args.slot and args.target_key == "all_due":
        _json_output(check_gate(slot=args.slot, automation_enabled=False, execution_mode=args.mode))
        return 0

    try:
        owner_ids = _owners_from_environment()
        repository = (
            repository_factory()
            if repository_factory is not None
            else _create_repository_from_environment()
        )
        current = now or datetime.now(AMMAN)
        owner_gates: list[tuple[str, dict[str, object]]] = []
        for owner_id in owner_ids:
            owner_gates.append((owner_id, check_due_gate(
                repository,
                owner_id,
                target_key=args.target_key,
                allow_manual_window_override=args.allow_manual_window_override,
                allowed_owner_ids=owner_ids,
                now=current,
                execution_mode=args.mode,
            )))
        due_targets = sorted({
            target
            for _owner_id, owner_gate in owner_gates
            for target in owner_gate["due_targets"]
        })
        due_slots = sorted({
            slot
            for _owner_id, owner_gate in owner_gates
            for slot in owner_gate["due_slots"]
        })
        aggregate_gate = {
            "status": "ready" if any(gate["needs_run"] for _owner_id, gate in owner_gates) else "no_op",
            "timezone": "Asia/Amman",
            "local_time": current.astimezone(AMMAN).isoformat(),
            "target_key": args.target_key,
            "owner_count": len(owner_ids),
            "due_slots": due_slots,
            "due_targets": due_targets,
            "needs_run": any(gate["needs_run"] for _owner_id, gate in owner_gates),
            "needs_ffmpeg": any(gate["needs_ffmpeg"] for _owner_id, gate in owner_gates),
            "allow_manual_window_override": bool(args.allow_manual_window_override),
            "execution_mode": args.mode,
            "per_owner": [{
                "needs_run": bool(gate["needs_run"]),
                "needs_ffmpeg": bool(gate["needs_ffmpeg"]),
                "due_slots": gate["due_slots"],
                "due_targets": gate["due_targets"],
            } for _owner_id, gate in owner_gates],
        }
        if args.check_gate:
            _json_output(aggregate_gate)
            return 0
        if not aggregate_gate["needs_run"]:
            _json_output({
                **aggregate_gate,
                "status": "no_op",
                "reason": "no_due_schedule",
            })
            return 0
        if aggregate_gate["needs_ffmpeg"]:
            _json_output({
                **aggregate_gate,
                "status": "blocked",
                "error_code": "ffmpeg_required",
            })
            return 2

        owner_results: list[dict[str, object]] = []
        all_results: list[dict[str, object]] = []
        for owner_index, (owner_id, gate) in enumerate(owner_gates, start=1):
            if not gate["needs_run"]:
                continue
            handlers = (
                handlers_factory(repository, owner_id, gate["due_targets"])
                if handlers_factory is not None
                else _build_runtime_handlers(repository, owner_id, gate["due_targets"])
            )
            results = run_due_targets(
                repository,
                owner_id,
                handlers,
                target_key=args.target_key,
                allow_manual_window_override=args.allow_manual_window_override,
                allowed_owner_ids=owner_ids,
                now=current,
                gate=gate,
                execution_mode=args.mode,
            )
            all_results.extend(results)
            owner_results.append({
                "owner_index": owner_index,
                "results": results,
            })
        run_status = overall_status(all_results)
        failed = run_status == "failed"
        _json_output({
            "status": run_status,
            "execution_mode": args.mode,
            "target_key": args.target_key,
            "owner_count": len(owner_ids),
            "results_by_owner": owner_results,
        })
        return 1 if failed else 0
    except WorkerSafetyError as error:
        _json_output({"status": "blocked", "error_code": error.error_code})
        return 2
    except Exception:
        _json_output({"status": "failed", "error_code": "worker_runtime_failed"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
