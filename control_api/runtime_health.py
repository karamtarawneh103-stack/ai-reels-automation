"""Build safe, owner-facing runtime health summaries for HT STUDIO."""
from __future__ import annotations

import re
from datetime import datetime, time as clock_time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PUBLISH_TARGETS = {
    "facebook_news_publish",
    "instagram_reels_publish",
    "youtube_video_publish",
}
ACTIVE_JOB_STATES = {"preparing", "publishing"}
QUEUED_JOB_STATES = {"queued", "failed_retryable"}
SCHEDULER_TICK_STALE_SECONDS = 10 * 60
SCHEDULER_CATCH_UP_SECONDS = 6 * 60 * 60
SCHEDULER_DISPATCH_EARLY_SECONDS = 25 * 60

ACCOUNT_LABELS = {
    "youtube": "YouTube",
    "facebook": "Facebook",
    "instagram": "Instagram",
}
EXPECTED_DISPLAY_NAMES = {"youtube": "HT STUDIO DESIGN"}
APPROVED_META_IDS = {
    "facebook": "1626432154290530",
    "instagram": "17841403590067206",
}


def _parse_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _valid_zone(value: object) -> ZoneInfo:
    name = str(value or "Asia/Amman")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return ZoneInfo("Asia/Amman")


def _slot_datetime(schedule: dict[str, Any], now: datetime) -> tuple[datetime | None, bool]:
    """Return today's eligible slot and whether its six-hour catch-up window was missed."""
    if schedule.get("enabled") is not True:
        return None, False
    if str(schedule.get("target_key") or "") not in PUBLISH_TARGETS:
        return None, False

    zone = _valid_zone(schedule.get("timezone"))
    local_now = now.astimezone(zone)
    slots = schedule.get("schedule_slots")
    if not isinstance(slots, list):
        return None, False

    next_run = _parse_datetime(schedule.get("next_run_at"))
    last_run = _parse_datetime(schedule.get("last_run_at"))
    for slot in slots:
        if not isinstance(slot, dict):
            continue
        raw_time = str(slot.get("local_time") or "")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", raw_time):
            continue
        weekdays = slot.get("weekdays")
        if not isinstance(weekdays, list) or local_now.weekday() not in weekdays:
            continue
        hour, minute = (int(part) for part in raw_time.split(":"))
        slot_local = datetime.combine(local_now.date(), clock_time(hour, minute), tzinfo=zone)
        slot_utc = slot_local.astimezone(timezone.utc)
        if last_run is not None and last_run >= slot_utc:
            continue
        if next_run is not None and slot_utc < next_run - timedelta(seconds=1):
            continue

        dispatch_at = slot_utc
        if next_run is None:
            dispatch_at -= timedelta(seconds=SCHEDULER_DISPATCH_EARLY_SECONDS)
        elapsed = (now - dispatch_at).total_seconds()
        slot_age = (now - slot_utc).total_seconds()
        if elapsed >= 0 and slot_age <= SCHEDULER_CATCH_UP_SECONDS:
            return slot_utc, False
        if slot_age > SCHEDULER_CATCH_UP_SECONDS:
            return slot_utc, True
    return None, False


def _next_enabled_slot(schedules: list[dict[str, Any]], now: datetime) -> datetime | None:
    candidates: list[datetime] = []
    for schedule in schedules:
        if schedule.get("enabled") is not True:
            continue
        if str(schedule.get("target_key") or "") not in PUBLISH_TARGETS:
            continue
        stored_next = _parse_datetime(schedule.get("next_run_at"))
        if stored_next is not None and stored_next > now:
            candidates.append(stored_next)
            continue
        zone = _valid_zone(schedule.get("timezone"))
        local_now = now.astimezone(zone)
        slots = schedule.get("schedule_slots")
        if not isinstance(slots, list):
            continue
        last_run = _parse_datetime(schedule.get("last_run_at"))
        for offset in range(8):
            day = local_now.date() + timedelta(days=offset)
            for slot in slots:
                if not isinstance(slot, dict):
                    continue
                raw_time = str(slot.get("local_time") or "")
                if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", raw_time):
                    continue
                weekdays = slot.get("weekdays")
                if not isinstance(weekdays, list) or day.weekday() not in weekdays:
                    continue
                hour, minute = (int(part) for part in raw_time.split(":"))
                slot_local = datetime.combine(day, clock_time(hour, minute), tzinfo=zone)
                slot_utc = slot_local.astimezone(timezone.utc)
                if slot_utc > now and (last_run is None or last_run < slot_utc):
                    candidates.append(slot_utc)
    return min(candidates) if candidates else None


def build_scheduler_health(
    schedules: list[dict[str, Any]],
    publish_jobs: list[dict[str, Any]],
    latest_tick: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    tick_log_available: bool = True,
) -> dict[str, Any]:
    """Summarize the scheduler without treating normal idle periods as an outage."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)

    enabled_schedules = [
        item for item in schedules
        if item.get("enabled") is True and str(item.get("target_key") or "") in PUBLISH_TARGETS
    ]
    due_slots: list[datetime] = []
    missed_slots: list[datetime] = []
    for schedule in enabled_schedules:
        slot_time, missed = _slot_datetime(schedule, current)
        if slot_time is not None:
            due_slots.append(slot_time)
        if missed and slot_time is not None:
            missed_slots.append(slot_time)

    active_jobs: list[dict[str, Any]] = []
    for job in publish_jobs:
        state = str(job.get("status") or "").lower()
        scheduled_for = _parse_datetime(job.get("scheduled_for"))
        locked_until = _parse_datetime(job.get("locked_until"))
        if state in ACTIVE_JOB_STATES and (locked_until is None or locked_until > current):
            active_jobs.append(job)
        elif state in QUEUED_JOB_STATES and scheduled_for is not None and scheduled_for <= current:
            active_jobs.append(job)

    tick_created = _parse_datetime((latest_tick or {}).get("created_at"))
    tick_received = _parse_datetime((latest_tick or {}).get("received_at"))
    tick_finished = _parse_datetime((latest_tick or {}).get("finished_at"))
    outcome = str((latest_tick or {}).get("outcome") or "").lower() or None
    tick_age = max(0, int((current - tick_created).total_seconds())) if tick_created else None
    next_run = _next_enabled_slot(enabled_schedules, current)

    # A completed scheduler check (including no_op) consumes the due slot it
    # evaluated. Do not keep warning about that same slot hours later merely
    # because tick rows are event-driven rather than written every minute.
    processed_due_slots = [
        slot for slot in due_slots
        if tick_created is not None
        and tick_finished is not None
        and outcome in {"completed", "no_op"}
        and tick_created >= slot - timedelta(seconds=SCHEDULER_DISPATCH_EARLY_SECONDS)
    ]
    unprocessed_due_slots = [slot for slot in due_slots if slot not in processed_due_slots]

    status_value = "idle"
    message = "لا توجد مهام نشر مستحقة الآن؛ الخمول طبيعي."
    warning = False
    expected_activity = bool(unprocessed_due_slots or active_jobs)

    if not tick_log_available:
        status_value = "unknown"
        message = "تعذر قراءة سجل إشارات المجدول؛ لا يمكن تأكيد آخر تشغيل."
        warning = True
    elif missed_slots and not (
        tick_created is not None
        and tick_finished is not None
        and outcome in {"completed", "no_op"}
        and any(tick_created >= slot - timedelta(seconds=SCHEDULER_DISPATCH_EARLY_SECONDS) for slot in missed_slots)
    ):
        status_value = "warning"
        message = "تجاوز موعد نشر نافذة الاستدراك البالغة ست ساعات دون تسجيل فحص مكتمل له."
        warning = True
    elif outcome in {"failed", "blocked"} and tick_age is not None and tick_age <= 24 * 60 * 60:
        status_value = "warning"
        message = "آخر تشغيل للمجدول انتهى بحالة تحتاج مراجعة."
        warning = True
    elif tick_created and tick_received is None and tick_age is not None and tick_age > SCHEDULER_TICK_STALE_SECONDS:
        status_value = "warning"
        message = "أُرسلت إشارة للمجدول ولم تصل إلى خدمة HT STUDIO خلال المهلة."
        warning = True
    elif tick_received and tick_finished is None:
        running_age = max(0, int((current - tick_received).total_seconds()))
        if running_age > SCHEDULER_TICK_STALE_SECONDS:
            status_value = "warning"
            message = "وصلت إشارة المجدول لكن تنفيذها لم يُسجّل اكتماله خلال المهلة."
            warning = True
        else:
            status_value = "running"
            message = "وصلت إشارة المجدول ويجري تنفيذ المهمة."
    elif expected_activity:
        if tick_created is None or tick_age is None or tick_age > SCHEDULER_TICK_STALE_SECONDS:
            status_value = "warning"
            message = "توجد مهمة نشر مستحقة، لكن لم تصل إشارة مجدول حديثة."
            warning = True
        elif outcome == "busy" and not active_jobs:
            status_value = "warning"
            message = "أُجّلت إشارة المجدول بسبب انشغال عامل سابق؛ لم تُرصد مهمة نشطة الآن."
            warning = True
        elif outcome == "busy":
            status_value = "running"
            message = "المجدول يعمل، وهناك مهمة أخرى تحت التنفيذ."
        else:
            status_value = "ok"
            message = "وصلت إشارة المجدول حديثاً؛ نتيجة آخر تشغيل مسجلة."
    elif processed_due_slots and tick_age is not None and tick_age <= SCHEDULER_TICK_STALE_SECONDS:
        status_value = "ok"
        message = "اكتمل فحص الموعد مؤخراً؛ لا يوجد منشور جاهز للتنفيذ."
    elif enabled_schedules:
        status_value = "scheduled"
        message = "الجدولة مفعّلة، ولا توجد مهمة مستحقة في هذه اللحظة."
    elif active_jobs:
        status_value = "running"
        message = "توجد مهمة نشر نشطة."
    
    outcome_labels = {
        "completed": "اكتمل التنفيذ",
        "no_op": "لا يوجد منشور جاهز؛ الفحص اكتمل بنجاح",
        "failed": "فشل التنفيذ",
        "blocked": "أوقفته ضوابط الأمان",
        "busy": "العامل مشغول بمهمة أخرى",
    }
    return {
        "status": status_value,
        "warning": warning,
        "message": message,
        "last_tick_at": tick_created.isoformat() if tick_created else None,
        "last_received_at": tick_received.isoformat() if tick_received else None,
        "last_finished_at": tick_finished.isoformat() if tick_finished else None,
        "last_outcome": outcome,
        "last_outcome_label": outcome_labels.get(outcome, "لا توجد نتيجة مسجلة" if not outcome else "نتيجة غير معروفة"),
        "last_tick_age_seconds": tick_age,
        "next_run_at": next_run.isoformat() if next_run else None,
        "enabled_publish_schedules": len(enabled_schedules),
        "due_publish_slots": len(due_slots),
        "active_publish_jobs": len(active_jobs),
        "checked_at": current.isoformat(),
    }


def build_account_health(
    connection_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return only safe account labels and connection metadata for the owner dashboard."""
    latest: dict[str, dict[str, Any]] = {}
    for row in connection_rows:
        if not isinstance(row, dict):
            continue
        platform = str(row.get("platform") or "").lower()
        if platform not in ACCOUNT_LABELS:
            continue
        if platform in APPROVED_META_IDS and str(row.get("external_account_id") or "") != APPROVED_META_IDS[platform]:
            continue
        current = latest.get(platform)
        if current is None or str(row.get("created_at") or "") > str(current.get("created_at") or ""):
            latest[platform] = row

    accounts = []
    for platform, label in ACCOUNT_LABELS.items():
        row = latest.get(platform)
        connection_status = str((row or {}).get("connection_status") or "").lower()
        account_name = str((row or {}).get("account_name") or "") or None
        status_value = "connected" if connection_status == "connected" else "attention" if row else "missing"
        attention_reason = None
        expected_name = EXPECTED_DISPLAY_NAMES.get(platform)
        if status_value == "connected" and expected_name and account_name != expected_name:
            status_value = "needs_review"
            attention_reason = (
                "اسم القناة المحفوظ لا يطابق الاسم المستهدف "
                f"{expected_name}؛ تحقّق من هوية القناة قبل النشر الفعلي."
            )
        elif status_value == "attention":
            attention_reason = "حالة الاتصال المسجلة تحتاج متابعة."
        elif status_value == "missing":
            attention_reason = "لا يوجد اتصال محفوظ لهذا الحساب."
        status_labels = {
            "connected": "مرتبط",
            "attention": "يحتاج متابعة",
            "needs_review": "مرتبط — يحتاج تحقق",
            "missing": "غير مربوط",
        }
        accounts.append({
            "platform": platform,
            "label": label,
            "account_name": account_name,
            "status": status_value,
            "status_label": status_labels[status_value],
            "attention_reason": attention_reason,
            "last_verified_at": (row or {}).get("last_verified_at"),
            "last_error_code": (row or {}).get("last_error_code"),
        })
    return accounts
