"""Small, process-local sliding-window limits for sensitive HT STUDIO writes.

The application runs as a single Render web process today. If it is later scaled
horizontally, replace this in-memory store with a shared atomic store (for example,
Redis) before relying on a global cross-instance quota.
"""
from __future__ import annotations

import re
import threading
from collections import deque
from dataclasses import dataclass
from math import ceil
from time import monotonic
from typing import Callable


@dataclass(frozen=True)
class RateLimitRule:
    name: str
    limit: int
    window_seconds: int
    detail: str


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    remaining: int
    retry_after: int


_RULES = (
    (re.compile(r"/api/v1/oauth/[^/]+/start"), RateLimitRule(
        "oauth_start", 10, 600, "تجاوزت عدد محاولات بدء ربط الحسابات. حاول بعد قليل."
    )),
    (re.compile(r"/api/v1/studio/publish-now"), RateLimitRule(
        "publish_now", 5, 60, "تجاوزت عدد طلبات النشر خلال دقيقة. انتظر قليلاً قبل المحاولة مجدداً."
    )),
    (re.compile(r"/api/v1/studio/media/upload-url"), RateLimitRule(
        "media_upload_url", 10, 300, "تجاوزت عدد طلبات تجهيز رفع الملفات. حاول لاحقاً."
    )),
    (re.compile(r"/api/v1/studio/media/[^/]+/complete"), RateLimitRule(
        "media_upload_complete", 20, 300, "تجاوزت عدد طلبات إكمال رفع الملفات. حاول لاحقاً."
    )),
)


def rate_limit_rule_for_request(method: str, path: str) -> RateLimitRule | None:
    """Return a write-route policy; ordinary reads and OAuth callbacks stay unaffected."""
    if method.upper() != "POST":
        return None
    for pattern, rule in _RULES:
        if pattern.fullmatch(path):
            return rule
    return None


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window counter with bounded per-key memory."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = monotonic,
        max_buckets: int = 10_000,
        cleanup_interval: int = 60,
    ) -> None:
        self._clock = clock
        self._max_buckets = max(100, int(max_buckets))
        self._cleanup_interval = max(1, int(cleanup_interval))
        self._buckets: dict[str, deque[float]] = {}
        self._windows: dict[str, int] = {}
        self._last_cleanup = self._clock()
        self._lock = threading.Lock()

    def _cleanup(self, now: float) -> None:
        for key, events in list(self._buckets.items()):
            cutoff = now - self._windows.get(key, 1)
            while events and events[0] <= cutoff:
                events.popleft()
            if not events:
                self._buckets.pop(key, None)
                self._windows.pop(key, None)
        self._last_cleanup = now

    def check(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        """Consume one request or return a retry delay without consuming capacity."""
        if limit < 1 or window_seconds < 1:
            raise ValueError("Rate-limit values must be positive.")
        now = self._clock()
        with self._lock:
            if now - self._last_cleanup >= self._cleanup_interval:
                self._cleanup(now)

            events = self._buckets.get(key)
            if events is None:
                if len(self._buckets) >= self._max_buckets:
                    oldest = next(iter(self._buckets), None)
                    if oldest is not None:
                        self._buckets.pop(oldest, None)
                        self._windows.pop(oldest, None)
                events = deque()
                self._buckets[key] = events
            self._windows[key] = window_seconds

            cutoff = now - window_seconds
            while events and events[0] <= cutoff:
                events.popleft()

            if len(events) >= limit:
                retry_after = max(1, ceil(window_seconds - (now - events[0])))
                return RateLimitDecision(False, 0, retry_after)

            events.append(now)
            return RateLimitDecision(True, max(0, limit - len(events)), 0)
