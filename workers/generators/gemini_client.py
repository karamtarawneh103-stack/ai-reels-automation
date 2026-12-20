from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol
from zoneinfo import ZoneInfo

import requests


MAX_GEMINI_CALLS_PER_DAY = 4
MAX_OUTPUT_TOKENS = 900
FACEBOOK_GENERATION_TARGET = "facebook_news_generate"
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


class GeminiCallBudget:
    """Durable daily budget derived from owner-scoped Facebook generation job attempts."""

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
        self._reserved_attempts: set[tuple[str, int]] = set()

    def _now(self) -> datetime:
        value = self._now_override or datetime.now(timezone.utc)
        if value.tzinfo is None or value.utcoffset() is None:
            raise GeminiPermanentError("gemini_budget_clock_invalid")
        return value.astimezone(_AMMAN)

    def reserve_call(self, owner_user_id: str, job: Mapping[str, Any]) -> None:
        job_id = str(job.get("job_id") or job.get("id") or "")
        target_key = str(job.get("target_key") or "")
        try:
            attempt = int(job.get("attempts") or 0)
        except (TypeError, ValueError):
            raise GeminiPermanentError("gemini_job_attempt_invalid") from None
        if target_key != FACEBOOK_GENERATION_TARGET or not job_id or attempt < 1:
            raise GeminiPermanentError("gemini_budget_job_invalid")

        now = self._now()
        attempt_key = (job_id, attempt)
        with self._lock:
            if attempt_key in self._reserved_attempts:
                raise GeminiPermanentError("gemini_duplicate_call_for_attempt")
            if self._calls_in_process >= MAX_GEMINI_CALLS_PER_DAY:
                raise GeminiPermanentError("gemini_daily_limit_reached")

            try:
                jobs = self._repository.list_publish_jobs(owner_user_id, limit=500)
            except Exception:
                raise GeminiTransientError("gemini_budget_unavailable") from None

            durable_attempts = 0
            current_attempt_seen = False
            for row in jobs:
                if not isinstance(row, Mapping):
                    continue
                if str(row.get("owner_user_id") or owner_user_id) != owner_user_id:
                    continue
                if row.get("target_key") != FACEBOOK_GENERATION_TARGET:
                    continue
                try:
                    attempts = max(0, int(row.get("attempts") or 0))
                except (TypeError, ValueError):
                    raise GeminiPermanentError("gemini_budget_data_invalid") from None
                row_id = str(row.get("id") or row.get("job_id") or "")
                if row_id == job_id and attempts >= attempt:
                    current_attempt_seen = True
                if attempts == 0:
                    continue
                timestamp = _as_aware_datetime(row.get("updated_at"))
                if timestamp is None:
                    timestamp = _as_aware_datetime(row.get("scheduled_for"))
                if timestamp is None:
                    raise GeminiPermanentError("gemini_budget_timestamp_invalid")
                if timestamp.astimezone(_AMMAN).date() == now.date():
                    durable_attempts += attempts

            # The current claim must be present in the durable query. A total of
            # four includes the current fourth call; the fifth claim is blocked.
            if not current_attempt_seen:
                raise GeminiPermanentError("gemini_budget_current_job_missing")
            if durable_attempts > MAX_GEMINI_CALLS_PER_DAY:
                raise GeminiPermanentError("gemini_daily_limit_reached")

            self._reserved_attempts.add(attempt_key)
            self._calls_in_process += 1


class GeminiClient:
    """Single-attempt Gemini JSON client. It deliberately has no retry path."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        session: Any | None = None,
        budget: GeminiCallBudget,
        timeout_seconds: float = 60,
    ) -> None:
        self._api_key = (api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")).strip()
        self._model = (model if model is not None else os.getenv("GEMINI_MODEL", "gemini-3.8-flash")).strip()
        if not self._model or not _MODEL_PATTERN.fullmatch(self._model):
            raise GeminiPermanentError("gemini_model_invalid")
        self._session = session or requests.Session()
        self._budget = budget
        self._timeout = max(1.0, min(float(timeout_seconds), 120.0))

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

        self._budget.reserve_call(owner_user_id, job)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self._model}:generateContent"
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.25,
                "maxOutputTokens": max_output_tokens,
                "responseMimeType": "application/json",
                "responseSchema": dict(response_schema),
            },
        }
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
        except requests.RequestException:
            raise GeminiTransientError("gemini_network_error") from None
        except Exception:
            raise GeminiTransientError("gemini_transport_error") from None

        status = int(getattr(response, "status_code", 0) or 0)
        if status == 429:
            raise GeminiPermanentError("gemini_quota_exceeded")
        if 400 <= status < 500:
            raise GeminiPermanentError("gemini_http_4xx")
        if status >= 500 or status == 0:
            raise GeminiTransientError("gemini_http_5xx")
        if not 200 <= status < 300:
            raise GeminiPermanentError("gemini_http_unexpected")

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
