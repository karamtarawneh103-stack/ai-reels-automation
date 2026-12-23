\
"""Timezone-safe calculation of upcoming Asia/Amman schedule slots."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ScheduleTimezoneError(ValueError):
    """The requested timezone or recurring schedule cannot be represented safely."""


def _parse_hhmm(value: str) -> time:
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise ScheduleTimezoneError("Schedule times must use HH:MM.")
    try:
        return time(int(value[:2]), int(value[3:]))
    except ValueError as exc:
        raise ScheduleTimezoneError("Schedule times must use a valid 24-hour HH:MM value.") from exc


def _zone(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        if name == "Asia/Amman":
            return timezone(timedelta(hours=3))
        raise ScheduleTimezoneError("Unknown IANA timezone.") from exc


def ensure_no_seasonal_offset(timezone_name: str, reference_year: int) -> ZoneInfo:
    """Reject timezones whose UTC offset changes during the schedule year."""
    zone = _zone(timezone_name)
    offsets = {datetime(reference_year, month, 15, 12, tzinfo=zone).utcoffset() for month in (1, 4, 7, 10)}
    if len(offsets) != 1:
        raise ScheduleTimezoneError(f"{timezone_name} changes UTC offset during {reference_year}.")
    return zone


def next_local_run_for_slots(
    slots: list[dict[str, object]],
    timezone_name: str = "Asia/Amman",
    *,
    now: datetime | None = None,
) -> datetime:
    """Return the next UTC occurrence across independently configured local slots."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ScheduleTimezoneError("Current time must be timezone-aware.")
    if timezone_name != "Asia/Amman":
        raise ScheduleTimezoneError("Schedules must use Asia/Amman.")
    if not slots:
        raise ScheduleTimezoneError("At least one schedule slot is required.")
    zone = ensure_no_seasonal_offset(timezone_name, current.astimezone(timezone.utc).year)
    local_now = current.astimezone(zone)
    candidates: list[datetime] = []
    seen: set[tuple[str, tuple[int, ...]]] = set()
    for slot in slots:
        if not isinstance(slot, dict):
            raise ScheduleTimezoneError("Each schedule slot must be an object.")
        raw_time = slot.get("local_time")
        if not isinstance(raw_time, str) or len(raw_time) != 5 or raw_time[2] != ":":
            raise ScheduleTimezoneError("Schedule times must use HH:MM.")
        try:
            parsed = time(int(raw_time[:2]), int(raw_time[3:]))
        except ValueError as exc:
            raise ScheduleTimezoneError("Schedule times must use a valid 24-hour HH:MM value.") from exc
        days = slot.get("weekdays")
        if not isinstance(days, (list, tuple)) or not days:
            raise ScheduleTimezoneError("Each schedule slot requires weekdays.")
        if any(type(day) is not int or day < 0 or day > 6 for day in days):
            raise ScheduleTimezoneError("Weekdays must use Monday=0 through Sunday=6.")
        if len(set(days)) != len(days):
            raise ScheduleTimezoneError("Weekdays within a slot must be unique.")
        key = (parsed.strftime("%H:%M"), tuple(sorted(days)))
        if key in seen:
            raise ScheduleTimezoneError("Duplicate schedule slots are not allowed.")
        seen.add(key)
        for offset in range(0, 9):
            candidate_date = local_now.date() + timedelta(days=offset)
            if candidate_date.weekday() in days:
                candidate = datetime.combine(candidate_date, parsed, tzinfo=zone)
                if candidate > local_now:
                    candidates.append(candidate.astimezone(timezone.utc))
                    break
    if not candidates:
        raise ScheduleTimezoneError("No next schedule occurrence could be calculated.")
    return min(candidates)


__all__ = ["ScheduleTimezoneError", "ensure_no_seasonal_offset", "next_local_run_for_slots"]
