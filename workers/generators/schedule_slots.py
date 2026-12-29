from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any, Mapping, Sequence
from uuid import UUID
from zoneinfo import ZoneInfo


_AMMAN = ZoneInfo("Asia/Amman")


class PublicationScheduleError(RuntimeError):
    def __init__(self, error_code: str) -> None:
        self.error_code = error_code
        self.retryable = False
        super().__init__(error_code)


def next_publication_times(
    schedule_rows: Sequence[Mapping[str, Any]] | None,
    owner_user_id: str,
    target_key: str,
    after: datetime,
    count: int,
) -> list[datetime]:
    """Resolve the next publication times only from the owner's persisted schedule row."""
    try:
        owner_id = str(UUID(str(owner_user_id)))
    except (TypeError, ValueError, AttributeError):
        raise PublicationScheduleError("publication_schedule_owner_invalid") from None
    if not isinstance(after, datetime) or after.tzinfo is None or after.utcoffset() is None:
        raise PublicationScheduleError("publication_schedule_datetime_invalid")
    if not isinstance(target_key, str) or not target_key.strip():
        raise PublicationScheduleError("publication_schedule_target_invalid")
    if type(count) is not int or not 1 <= count <= 10:
        raise PublicationScheduleError("publication_schedule_count_invalid")

    rows = [
        row for row in (schedule_rows or [])
        if isinstance(row, Mapping)
        and str(row.get("owner_user_id") or "") == owner_id
        and row.get("target_key") == target_key
    ]
    if not rows:
        raise PublicationScheduleError("publication_schedule_missing")
    if len(rows) != 1:
        raise PublicationScheduleError("publication_schedule_ambiguous")
    row = rows[0]
    if row.get("enabled") is not True:
        raise PublicationScheduleError("publication_schedule_disabled")
    if row.get("execution_mode") not in {"dry_run", "live"} or row.get("require_approval") is not True:
        raise PublicationScheduleError("publication_schedule_unsafe")
    if row.get("timezone") != "Asia/Amman":
        raise PublicationScheduleError("publication_schedule_timezone_invalid")

    raw_slots = row.get("schedule_slots")
    if not isinstance(raw_slots, list) or not raw_slots:
        raise PublicationScheduleError("publication_schedule_slots_invalid")

    parsed_slots: list[tuple[time, frozenset[int]]] = []
    seen: set[tuple[str, tuple[int, ...]]] = set()
    for item in raw_slots:
        if not isinstance(item, Mapping):
            raise PublicationScheduleError("publication_schedule_slots_invalid")
        raw_time = item.get("local_time")
        weekdays = item.get("weekdays")
        if not isinstance(raw_time, str):
            raise PublicationScheduleError("publication_schedule_slots_invalid")
        try:
            local_time = time.fromisoformat(raw_time)
        except ValueError:
            raise PublicationScheduleError("publication_schedule_slots_invalid") from None
        if local_time.strftime("%H:%M") != raw_time:
            raise PublicationScheduleError("publication_schedule_slots_invalid")
        if not isinstance(weekdays, list) or not weekdays:
            raise PublicationScheduleError("publication_schedule_slots_invalid")
        parsed_weekdays: list[int] = []
        for weekday in weekdays:
            if type(weekday) is not int or not 0 <= weekday <= 6:
                raise PublicationScheduleError("publication_schedule_slots_invalid")
            parsed_weekdays.append(weekday)
        key = (raw_time, tuple(sorted(set(parsed_weekdays))))
        if key in seen:
            continue
        seen.add(key)
        parsed_slots.append((local_time, frozenset(parsed_weekdays)))

    local_after = after.astimezone(_AMMAN)
    candidates: list[datetime] = []
    for day_offset in range(0, 15):
        day = local_after.date() + timedelta(days=day_offset)
        for local_time, weekdays in parsed_slots:
            if day.weekday() not in weekdays:
                continue
            candidate = datetime.combine(day, local_time, tzinfo=_AMMAN)
            if candidate > local_after:
                candidates.append(candidate)

    unique = sorted(set(candidates))
    if len(unique) < count:
        raise PublicationScheduleError("publication_schedule_insufficient_slots")
    return unique[:count]
