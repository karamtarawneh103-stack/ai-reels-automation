"""The database wakes the platform when a publish slot is due.

GitHub's timer delivers the scheduled workflow hours late, so the database now does
the timing: every minute pg_cron asks whether a publish slot is due and, when one is,
pg_net posts a one-time tick id to this service (see the migration
``20261224000100_studio_scheduler_ticks.sql``). The platform accepts each tick once,
runs the due publish slots in the background with the same code the scheduled
workflow uses, and writes the outcome back on the tick row.

There is no shared secret: a tick id is a random UUID that only the database can
issue, it works once, and it expires after ten minutes.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from .studio_repository import SCHEDULER_TICK_OUTCOMES

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 512
MAX_ATTEMPTS_PER_MINUTE = 20
MAX_RECORDED_RESULTS = 50

_attempts: deque[float] = deque()
_attempts_lock = threading.Lock()
_run_lock = threading.Lock()


def parse_tick_id(body: object) -> str | None:
    """Return the canonical tick id from a request body, or None when it is not one."""
    if not isinstance(body, Mapping):
        return None
    raw = body.get("tick_id")
    if not isinstance(raw, str) or len(raw) != 36:
        return None
    try:
        return str(UUID(raw))
    except ValueError:
        return None


def allow_attempt(now: float | None = None) -> bool:
    """Bound how often this unauthenticated route may make the platform query the database."""
    current = time.monotonic() if now is None else now
    with _attempts_lock:
        while _attempts and current - _attempts[0] >= 60:
            _attempts.popleft()
        if len(_attempts) >= MAX_ATTEMPTS_PER_MINUTE:
            return False
        _attempts.append(current)
        return True


def try_begin_run() -> bool:
    """Reserve the single in-process run; False while an earlier tick is still running."""
    return _run_lock.acquire(blocking=False)


def run_accepted_tick(
    repository: Any,
    tick_id: str,
    run: Callable[[Any], Mapping[str, object]] | None = None,
) -> str:
    """Run the due publish slots for an accepted tick and record the outcome.

    The caller must hold the run reservation from ``try_begin_run``; it is released
    here. Never raises: every failure ends as an outcome on the tick row.
    """
    outcome = "failed"
    detail: dict[str, object] = {"error_code": "worker_runtime_failed"}
    try:
        from workers import runner

        try:
            summary = (run or runner.run_scheduled_publish_slots)(repository)
            status = str(summary.get("status") or "")
            results = summary.get("results")
            outcome = status if status in SCHEDULER_TICK_OUTCOMES else "failed"
            detail = {
                "local_time": summary.get("local_time"),
                "results": list(results)[:MAX_RECORDED_RESULTS] if isinstance(results, list) else [],
            }
        except runner.WorkerSafetyError as error:
            outcome, detail = "blocked", {"error_code": error.error_code}
    except Exception as exc:  # the outcome on the tick row is the report
        logger.error("Scheduler tick run failed: %s", type(exc).__name__)
    finally:
        try:
            repository.finish_scheduler_tick(tick_id, outcome, detail)
        except Exception as exc:
            logger.error("Scheduler tick outcome was not recorded: %s", type(exc).__name__)
        _run_lock.release()
    logger.info("Scheduler tick finished: %s", outcome)
    return outcome


def start_run_thread(repository: Any, tick_id: str) -> threading.Thread:
    """Run an accepted tick off the request thread; the reservation must already be held."""
    thread = threading.Thread(
        target=run_accepted_tick, args=(repository, tick_id), name="scheduler-tick"
    )
    thread.start()
    return thread
