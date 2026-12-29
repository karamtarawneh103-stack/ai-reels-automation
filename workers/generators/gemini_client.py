from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence
from zoneinfo import ZoneInfo

import requests


logger = logging.getLogger(__name__)

# Daily Gemini call budget across both automated generators:
# - facebook_news_generate: 1 call/run (up to 4 calls/day including retries)
# - instagram_reels_generate: up to 3 calls/run (1 per trend Reel script, up to 2 runs/day = 6 calls/day)
# Combined daily cap = 10 calls/day (well within free-tier RPD limits while preventing runaway loops).
MAX_FACEBOOK_CALLS_PER_ATTEMPT = 1
MAX_INSTAGRAM_CALLS_PER_ATTEMPT = 3
MAX_GEMINI_CALLS_PER_DAY = 10
MAX_OUTPUT_TOKENS = 900
DEFAULT_TIMEOUT_SECONDS = 150.0
MAX_TIMEOUT_SECONDS = 300.0
MAX_REQUEST_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS: tuple[float, ...] = (8.0, 16.0)
FACEBOOK_GENERATION_TARGET = "facebook_news_generate"
INSTAGRAM_GENERATION_TARGET = "instagram_reels_generate"
ALLOWED_GEMINI_TARGETS = frozenset({
    FACEBOOK_GENERATION_TARGET,
    INSTAGRAM_GENERATION_TARGET,
})
MAX_CALLS_PER_ATTEMPT: dict[str, int] = {
    FACEBOOK_GENERATION_TARGET: MAX_FACEBOOK_CALLS_PER_ATTEMPT,
    INSTAGRAM_GENERATION_TARGET: MAX_INSTAGRAM_CALLS_PER_ATTEMPT,
}
_AMMAN = ZoneInfo("Asia/Amman")
_MODEL_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class GeminiError(RuntimeError):
    retryable = False

    def __init__(self, error_code: str) -> None:
        self.error_code = error_code
        super().__init__(error_code)


class GeminiPermanentError(GeminiError):
    retryable = False


class GeminiTransientError(GeminiError):
    retryable = True


class GenerationBudgetRepository(Protocol):
    def list_publish_jobs(self, owner_user_id: str, limit: int = 100) -> list[dict[str, Any]]: ...


def _as_aware_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None and value.utcoffset() is not None else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _parse_fallback_models(
    raw: Sequence[str] | str | None,
    primary_model: str,
) -> tuple[str, ...]:
    source = os.getenv("GEMINI_FALLBACK_MODELS", "") if raw is None else raw
    items = source.split(",") if isinstance(source, str) else list(source)
    models: list[str] = []
    seen = {primary_model}
    for entry in items:
        candidate = str(entry or "").strip()
        if not candidate:
            continue
        if not _MODEL_PATTERN.fullmatch(candidate):
            raise GeminiPermanentError("gemini_model_invalid")
        if candidate not in seen:
            seen.add(candidate)
            models.append(candidate)
    return tuple(models)


class GeminiCallBudget:
    """Durable daily budget derived from owner-scoped Facebook and Instagram generation job attempts."""

    def __init__(
        self,
        repository: GenerationBudgetRepository,
        *,
        now: datetime | None = None,
    ) -> None:
        self._repository = repository
        self._now_override = now
        self._lock = threading.Lock()
        self._calls_in_process = 0
        self._reserved_attempt_counts: dict[tuple[str, int], int] = {}

    def _now(self) -> datetime:
        value = self._now_override or datetime.now(timezone.utc)
        if value.tzinfo is None or value.utcoffset() is None:
            raise GeminiPermanentError("gemini_budget_clock_invalid")
        return value.astimezone(_AMMAN)

    def reserve_call(self, owner_user_id: str, job: Mapping[str, Any]) -> None:
        job_id = str(job.get("job_id") or job.get("id") or "")
        target_key = str(job.get("target_key") or "")
        raw_attempt = job.get("attempts")
        if raw_attempt is None:
            passed_attempt = 0
        else:
            if isinstance(raw_attempt, bool):
                raise GeminiPermanentError("gemini_job_attempt_invalid")
            try:
                passed_attempt = int(raw_attempt)
            except (TypeError, ValueError):
                raise GeminiPermanentError("gemini_job_attempt_invalid") from None
        if target_key not in ALLOWED_GEMINI_TARGETS or not job_id:
            raise GeminiPermanentError("gemini_budget_job_invalid")

        now = self._now()
        max_for_attempt = MAX_CALLS_PER_ATTEMPT[target_key]
        with self._lock:
            if passed_attempt >= 1:
                early_key = (job_id, passed_attempt)
                if self._reserved_attempt_counts.get(early_key, 0) >= max_for_attempt:
                    raise GeminiPermanentError("gemini_duplicate_call_for_attempt")
            if self._calls_in_process >= MAX_GEMINI_CALLS_PER_DAY:
                raise GeminiPermanentError("gemini_daily_limit_reached")

            try:
                jobs = self._repository.list_publish_jobs(owner_user_id, limit=500)
            except Exception:
                raise GeminiTransientError("gemini_budget_unavailable") from None

            attempt = passed_attempt
            if attempt < 1:
                resolved_attempt = 0
                for row in jobs:
                    if not isinstance(row, Mapping):
                        continue
                    if str(row.get("owner_user_id") or owner_user_id) != owner_user_id:
                        continue
                    row_target = str(row.get("target_key") or "")
                    row_id = str(row.get("id") or row.get("job_id") or "")
                    if row_id == job_id and row_target == target_key:
                        try:
                            resolved_attempt = max(0, int(row.get("attempts") or 0))
                        except (TypeError, ValueError):
                            raise GeminiPermanentError("gemini_budget_data_invalid") from None
                        break
                if resolved_attempt < 1:
                    raise GeminiPermanentError("gemini_budget_job_invalid")
                attempt = resolved_attempt

            attempt_key = (job_id, attempt)
            used_in_attempt = self._reserved_attempt_counts.get(attempt_key, 0)
            if used_in_attempt >= max_for_attempt:
                raise GeminiPermanentError("gemini_duplicate_call_for_attempt")

            durable_calls = 0
            current_attempt_seen = False
            for row in jobs:
                if not isinstance(row, Mapping):
                    continue
                if str(row.get("owner_user_id") or owner_user_id) != owner_user_id:
                    continue
                row_target = str(row.get("target_key") or "")
                if row_target not in ALLOWED_GEMINI_TARGETS:
                    continue
                try:
                    attempts = max(0, int(row.get("attempts") or 0))
                except (TypeError, ValueError):
                    raise GeminiPermanentError("gemini_budget_data_invalid") from None
                row_id = str(row.get("id") or row.get("job_id") or "")
                is_current_job = row_id == job_id and row_target == target_key
                if is_current_job and attempts >= attempt:
                    current_attempt_seen = True
                if attempts == 0:
                    continue
                timestamp = _as_aware_datetime(row.get("updated_at"))
                if timestamp is None:
                    timestamp = _as_aware_datetime(row.get("scheduled_for"))
                if timestamp is None:
                    raise GeminiPermanentError("gemini_budget_timestamp_invalid")
                if timestamp.astimezone(_AMMAN).date() == now.date():
                    weight = MAX_CALLS_PER_ATTEMPT[row_target]
                    if is_current_job:
                        prior_attempts = max(0, attempts - 1)
                        durable_calls += prior_attempts * weight + (used_in_attempt + 1)
                    else:
                        durable_calls += attempts * weight

            if not current_attempt_seen:
                raise GeminiPermanentError("gemini_budget_current_job_missing")
            if durable_calls > MAX_GEMINI_CALLS_PER_DAY:
                raise GeminiPermanentError("gemini_daily_limit_reached")

            self._reserved_attempt_counts[attempt_key] = used_in_attempt + 1
            self._calls_in_process += 1


class GeminiClient:
    """Resilient Gemini JSON client with bounded retries, ascending backoff, and optional fallback models."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        fallback_models: Sequence[str] | str | None = None,
        session: Any | None = None,
        budget: GeminiCallBudget,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._api_key = (api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")).strip()
        self._model = (model if model is not None else os.getenv("GEMINI_MODEL", "gemini-3.8-flash")).strip()
        if not self._model or not _MODEL_PATTERN.fullmatch(self._model):
            raise GeminiPermanentError("gemini_model_invalid")
        self._fallback_models = _parse_fallback_models(fallback_models, self._model)
        self._session = session or requests.Session()
        self._budget = budget
        self._timeout = max(1.0, min(float(timeout_seconds), MAX_TIMEOUT_SECONDS))
        self._sleep = sleep or time.sleep

    def generate_json(
        self,
        *,
        owner_user_id: str,
        job: Mapping[str, Any],
        prompt: str,
        response_schema: Mapping[str, Any],
        max_output_tokens: int = MAX_OUTPUT_TOKENS,
    ) -> dict[str, Any]:
        if not self._api_key:
            raise GeminiPermanentError("gemini_api_key_missing")
        if type(max_output_tokens) is not int or not 1 <= max_output_tokens <= MAX_OUTPUT_TOKENS:
            raise GeminiPermanentError("gemini_output_limit_exceeded")
        if not isinstance(prompt, str) or not prompt.strip():
            raise GeminiPermanentError("gemini_prompt_missing")
        if not isinstance(response_schema, Mapping):
            raise GeminiPermanentError("gemini_schema_invalid")

        # Retries for the same request count as one single call in GeminiCallBudget.
        self._budget.reserve_call(owner_user_id, job)
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.25,
                "maxOutputTokens": max_output_tokens,
                "responseMimeType": "application/json",
                "responseSchema": dict(response_schema),
            },
        }
        models = (self._model, *self._fallback_models)
        response = None

        for attempt_index in range(MAX_REQUEST_ATTEMPTS):
            model_name = models[min(attempt_index, len(models) - 1)]
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            try:
                response = self._session.post(
                    url,
                    headers={
                        "x-goog-api-key": self._api_key,
                        "Content-Type": "application/json",
                    },
                    json=body,
                    timeout=self._timeout,
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                logger.warning(
                    "Gemini request attempt %d/%d failed with %s",
                    attempt_index + 1,
                    MAX_REQUEST_ATTEMPTS,
                    type(exc).__name__,
                )
                if attempt_index + 1 < MAX_REQUEST_ATTEMPTS:
                    self._sleep(RETRY_BACKOFF_SECONDS[attempt_index])
                    continue
                raise GeminiTransientError("gemini_network_error") from None
            except Exception as exc:
                logger.warning(
                    "Gemini request attempt %d/%d failed with %s",
                    attempt_index + 1,
                    MAX_REQUEST_ATTEMPTS,
                    type(exc).__name__,
                )
                if attempt_index + 1 < MAX_REQUEST_ATTEMPTS:
                    self._sleep(RETRY_BACKOFF_SECONDS[attempt_index])
                    continue
                raise GeminiTransientError("gemini_transport_error") from None

            status = int(getattr(response, "status_code", 0) or 0)
            if status in {408, 429} or status >= 500 or status == 0:
                logger.warning(
                    "Gemini request attempt %d/%d returned HTTP %d",
                    attempt_index + 1,
                    MAX_REQUEST_ATTEMPTS,
                    status,
                )
                if attempt_index + 1 < MAX_REQUEST_ATTEMPTS:
                    self._sleep(RETRY_BACKOFF_SECONDS[attempt_index])
                    continue
                if status == 408:
                    raise GeminiTransientError("gemini_http_408")
                if status == 429:
                    raise GeminiTransientError("gemini_quota_exceeded")
                raise GeminiTransientError("gemini_http_5xx")
            if 400 <= status < 500:
                logger.warning(
                    "Gemini request attempt %d/%d returned HTTP %d",
                    attempt_index + 1,
                    MAX_REQUEST_ATTEMPTS,
                    status,
                )
                if status == 404 and attempt_index + 1 < len(models) and attempt_index + 1 < MAX_REQUEST_ATTEMPTS:
                    self._sleep(RETRY_BACKOFF_SECONDS[attempt_index])
                    continue
                raise GeminiPermanentError("gemini_http_4xx")
            if not 200 <= status < 300:
                logger.warning(
                    "Gemini request attempt %d/%d returned HTTP %d",
                    attempt_index + 1,
                    MAX_REQUEST_ATTEMPTS,
                    status,
                )
                raise GeminiPermanentError("gemini_http_unexpected")
            break

        try:
            payload = response.json()
        except Exception:
            raise GeminiPermanentError("gemini_invalid_response") from None
        if not isinstance(payload, Mapping):
            raise GeminiPermanentError("gemini_invalid_response")
        prompt_feedback = payload.get("promptFeedback")
        if isinstance(prompt_feedback, Mapping) and prompt_feedback.get("blockReason"):
            raise GeminiPermanentError("gemini_safety_blocked")
        candidates = payload.get("candidates")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], Mapping):
            raise GeminiPermanentError("gemini_empty_response")
        candidate = candidates[0]
        if candidate.get("finishReason") in {"MAX_TOKENS", "SAFETY", "RECITATION"}:
            raise GeminiPermanentError("gemini_response_incomplete")
        content = candidate.get("content")
        parts = content.get("parts") if isinstance(content, Mapping) else None
        if not isinstance(parts, list):
            raise GeminiPermanentError("gemini_empty_response")
        text_parts = [part.get("text", "") for part in parts if isinstance(part, Mapping)]
        raw = "".join(value for value in text_parts if isinstance(value, str)).strip()
        try:
            result = json.loads(raw)
        except (TypeError, ValueError):
            raise GeminiPermanentError("gemini_invalid_json") from None
        if not isinstance(result, dict):
            raise GeminiPermanentError("gemini_json_object_required")
        return result
