import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from workers.generators.gemini_client import (
    MAX_GEMINI_CALLS_PER_DAY,
    MAX_OUTPUT_TOKENS,
    GeminiCallBudget,
    GeminiClient,
    GeminiPermanentError,
    GeminiTransientError,
)

OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 19, 7, 5, tzinfo=ZoneInfo("Asia/Amman"))
JOB = {
    "id": "job-1",
    "owner_user_id": OWNER,
    "target_key": "facebook_news_generate",
    "attempts": 1,
    "updated_at": NOW.astimezone(timezone.utc).isoformat(),
}


class FakeRepository:
    def __init__(self, jobs=None, error=None):
        self.jobs = list([dict(JOB)] if jobs is None else jobs)
        self.error = error
        self.calls = []

    def list_publish_jobs(self, owner_user_id, limit=100):
        self.calls.append((owner_user_id, limit))
        if self.error:
            raise self.error
        return [dict(row) for row in self.jobs if row.get("owner_user_id", owner_user_id) == owner_user_id]


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self.payload = payload

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response or FakeResponse(200, {
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": '{"posts":[{"title":"?????","message":"??"}]}'}]},
            }]
        })
        self.error = error
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        return self.response


class GeminiClientTests(unittest.TestCase):
    def _client(self, response=None, jobs=None, error=None):
        repository = FakeRepository(jobs=jobs, error=error)
        budget = GeminiCallBudget(repository, now=NOW)
        session = FakeSession(response=response)
        client = GeminiClient(
            api_key="test-secret",
            model="gemini-3.8-flash",
            session=session,
            budget=budget,
        )
        return client, repository, session, budget

    def test_success_returns_json_and_caps_generation_config(self):
        client, _repo, session, _budget = self._client()
        result = client.generate_json(
            owner_user_id=OWNER,
            job=JOB,
            prompt="Generate two posts.",
            response_schema={"type": "OBJECT", "properties": {"posts": {"type": "ARRAY"}}},
        )
        self.assertEqual(result["posts"][0]["title"], "?????")
        self.assertEqual(len(session.calls), 1)
        body = session.calls[0][1]["json"]
        self.assertEqual(body["generationConfig"]["maxOutputTokens"], 900)
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        self.assertNotIn("googleSearch", body)
        self.assertNotIn("tools", body)

    def test_output_tokens_cannot_exceed_900(self):
        client, _repo, session, _budget = self._client()
        with self.assertRaises(GeminiPermanentError) as caught:
            client.generate_json(
                owner_user_id=OWNER, job=JOB, prompt="x",
                response_schema={"type": "OBJECT"}, max_output_tokens=901,
            )
        self.assertEqual(caught.exception.error_code, "gemini_output_limit_exceeded")
        self.assertEqual(session.calls, [])

    def test_http_429_is_permanent_and_never_retried(self):
        client, _repo, session, _budget = self._client(FakeResponse(429, {}))
        with self.assertRaises(GeminiPermanentError) as caught:
            client.generate_json(
                owner_user_id=OWNER, job=JOB, prompt="x",
                response_schema={"type": "OBJECT"},
            )
        self.assertEqual(caught.exception.error_code, "gemini_quota_exceeded")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(len(session.calls), 1)

    def test_other_4xx_is_permanent_and_never_retried(self):
        client, _repo, session, _budget = self._client(FakeResponse(403, {}))
        with self.assertRaises(GeminiPermanentError) as caught:
            client.generate_json(
                owner_user_id=OWNER, job=JOB, prompt="x",
                response_schema={"type": "OBJECT"},
            )
        self.assertEqual(caught.exception.error_code, "gemini_http_4xx")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(len(session.calls), 1)

    def test_5xx_is_retryable_by_job_policy_but_client_does_not_retry(self):
        client, _repo, session, _budget = self._client(FakeResponse(503, {}))
        with self.assertRaises(GeminiTransientError) as caught:
            client.generate_json(
                owner_user_id=OWNER, job=JOB, prompt="x",
                response_schema={"type": "OBJECT"},
            )
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(len(session.calls), 1)

    def test_network_error_is_retryable_but_client_does_not_retry(self):
        repository = FakeRepository()
        budget = GeminiCallBudget(repository, now=NOW)
        session = FakeSession(error=OSError("private transport detail"))
        client = GeminiClient(
            api_key="test-secret", model="gemini-3.8-flash",
            session=session, budget=budget,
        )
        with self.assertRaises(GeminiTransientError) as caught:
            client.generate_json(
                owner_user_id=OWNER, job=JOB, prompt="x",
                response_schema={"type": "OBJECT"},
            )
        self.assertEqual(caught.exception.error_code, "gemini_transport_error")
        self.assertEqual(len(session.calls), 1)
        self.assertNotIn("private transport detail", str(caught.exception))

    def test_budget_allows_fourth_call_and_blocks_fifth(self):
        rows = []
        for index in range(3):
            rows.append({
                "id": f"job-{index}",
                "owner_user_id": OWNER,
                "target_key": "facebook_news_generate",
                "attempts": 1,
                "updated_at": NOW.astimezone(timezone.utc).isoformat(),
            })
        current = {
            "id": "job-current",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }
        rows.append(current)
        repository = FakeRepository(rows)
        budget = GeminiCallBudget(repository, now=NOW)
        budget.reserve_call(OWNER, current)
        self.assertEqual(MAX_GEMINI_CALLS_PER_DAY, 4)
        fifth = {
            "id": "job-fifth",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }
        rows.append(fifth)
        with self.assertRaises(GeminiPermanentError) as caught:
            GeminiCallBudget(FakeRepository(rows), now=NOW).reserve_call(OWNER, fifth)
        self.assertEqual(caught.exception.error_code, "gemini_daily_limit_reached")

    def test_budget_counts_only_facebook_news_generation_attempts(self):
        rows = [
            {
                "id": f"ig-{index}", "owner_user_id": OWNER,
                "target_key": "instagram_reels_generate", "attempts": 10,
                "updated_at": NOW.astimezone(timezone.utc).isoformat(),
            }
            for index in range(3)
        ] + [
            {
                "id": f"fb-{index}", "owner_user_id": OWNER,
                "target_key": "facebook_news_generate", "attempts": 1,
                "updated_at": NOW.astimezone(timezone.utc).isoformat(),
            }
            for index in range(3)
        ]
        current = {
            "id": "fb-current", "owner_user_id": OWNER,
            "target_key": "facebook_news_generate", "attempts": 1,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }
        rows.append(current)
        budget = GeminiCallBudget(FakeRepository(rows), now=NOW)
        budget.reserve_call(OWNER, current)

    def test_budget_rejects_duplicate_call_for_same_job_attempt(self):
        budget = GeminiCallBudget(FakeRepository(), now=NOW)
        budget.reserve_call(OWNER, JOB)
        with self.assertRaises(GeminiPermanentError) as caught:
            budget.reserve_call(OWNER, JOB)
        self.assertEqual(caught.exception.error_code, "gemini_duplicate_call_for_attempt")

    def test_budget_fails_closed_when_job_query_fails(self):
        budget = GeminiCallBudget(FakeRepository(error=RuntimeError("db detail")), now=NOW)
        with self.assertRaises(GeminiTransientError) as caught:
            budget.reserve_call(OWNER, JOB)
        self.assertEqual(caught.exception.error_code, "gemini_budget_unavailable")

    def test_budget_fails_closed_when_current_claim_is_missing_from_owner_query(self):
        budget = GeminiCallBudget(FakeRepository(jobs=[]), now=NOW)
        with self.assertRaises(GeminiPermanentError) as caught:
            budget.reserve_call(OWNER, JOB)
        self.assertEqual(caught.exception.error_code, "gemini_budget_current_job_missing")

    def test_budget_rejects_non_facebook_generation_job(self):
        budget = GeminiCallBudget(FakeRepository(), now=NOW)
        with self.assertRaises(GeminiPermanentError) as caught:
            budget.reserve_call(OWNER, {
                "id": "ig-job", "target_key": "instagram_reels_generate", "attempts": 1,
            })
        self.assertEqual(caught.exception.error_code, "gemini_budget_job_invalid")


if __name__ == "__main__":
    unittest.main()
