from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import requests

from workers.generators.gemini_client import (
    DEFAULT_FALLBACK_MODELS,
    DEFAULT_PRIMARY_MODEL,
    MAX_FACEBOOK_CALLS_PER_ATTEMPT,
    MAX_GEMINI_CALLS_PER_DAY,
    MAX_INSTAGRAM_CALLS_PER_ATTEMPT,
    PRE_CALL_ERROR_CODES,
    GeminiCallBudget,
    GeminiClient,
    GeminiPermanentError,
    _parse_fallback_models,
)
from workers.generators.instagram_reels_generator import (
    WIKIMEDIA_USER_AGENT,
    WikimediaCommonsClient,
    WikimediaError,
    WikimediaVideoCandidate,
    download_wikimedia_only_scene_videos,
    generate_reel_artifact,
)
from workers.runner import _safe_handler_summary, main as runner_main


OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)


class _FakeBudgetRepo:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = list(rows)

    def list_publish_jobs(self, owner_user_id: str, limit: int = 100) -> list[dict]:
        return [dict(row) for row in self.rows]


class _FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        payload: dict | None = None,
        url: str = "https://commons.wikimedia.org/w/api.php",
        content: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.url = url
        self.content = content
        self.headers = headers or {}

    def json(self):
        return self._payload

    def iter_content(self, chunk_size: int = 1024):
        if self.content:
            yield self.content


class _FakeGeminiSession:
    def __init__(self, responses: list[_FakeResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def post(self, url, *, headers=None, json=None, timeout=None, allow_redirects=None):
        self.calls.append({
            "url": url,
            "headers": dict(headers or {}),
            "json": json,
            "timeout": timeout,
            "allow_redirects": allow_redirects,
        })
        item = self._responses.pop(0) if self._responses else _FakeResponse(status_code=500)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeWikimediaSession:
    def __init__(self, responses: list[_FakeResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def get(self, url, *, params=None, headers=None, timeout=None, stream=False, allow_redirects=None):
        self.calls.append({
            "url": url,
            "params": dict(params or {}) if params is not None else None,
            "headers": dict(headers or {}),
            "timeout": timeout,
            "stream": stream,
            "allow_redirects": allow_redirects,
        })
        item = self._responses.pop(0) if self._responses else _FakeResponse(status_code=200, payload={"query": {"pages": []}})
        if isinstance(item, Exception):
            raise item
        return item


def _make_wikimedia_page(
    *,
    title: str,
    url: str,
    size: int,
    mime: str = "video/mp4",
    license_name: str = "CC BY 4.0",
    license_url: str = "https://creativecommons.org/licenses/by/4.0/",
    artist: str = "Author",
) -> dict:
    return {
        "title": title,
        "imageinfo": [
            {
                "url": url,
                "mime": mime,
                "size": size,
                "extmetadata": {
                    "LicenseShortName": {"value": license_name},
                    "LicenseUrl": {"value": license_url},
                    "Artist": {"value": artist},
                    "Credit": {"value": artist},
                    "ImageDescription": {"value": "Sample clip"},
                },
            }
        ],
    }


def _make_candidate(name: str, size_bytes: int) -> WikimediaVideoCandidate:
    return WikimediaVideoCandidate(
        title=f"File:{name}.mp4",
        source_page_url=f"https://commons.wikimedia.org/wiki/File:{name}.mp4",
        download_url=f"https://upload.wikimedia.org/wikipedia/commons/a/a1/{name}.mp4",
        mime_type="video/mp4",
        size_bytes=size_bytes,
        license_short_name="CC BY 4.0",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        artist="Creator",
        credit="Creator",
        description="Test clip",
    )


class GeminiBudgetRealRowsTests(unittest.TestCase):
    def _today_real_rows(self) -> list[dict]:
        ts = NOW.isoformat()
        return [
            {
                "id": "fb-unsafe-1",
                "owner_user_id": OWNER,
                "target_key": "facebook_news_generate",
                "status": "failed_permanent",
                "error_code": "publication_schedule_unsafe",
                "attempts": 1,
                "updated_at": ts,
            },
            {
                "id": "ig-unsafe-1",
                "owner_user_id": OWNER,
                "target_key": "instagram_reels_generate",
                "status": "failed_permanent",
                "error_code": "publication_schedule_unsafe",
                "attempts": 1,
                "updated_at": ts,
            },
            {
                "id": "fb-budget-invalid-1",
                "owner_user_id": OWNER,
                "target_key": "facebook_news_generate",
                "status": "failed_permanent",
                "error_code": "gemini_budget_job_invalid",
                "attempts": 1,
                "updated_at": ts,
            },
            {
                "id": "ig-wm-missing-1",
                "owner_user_id": OWNER,
                "target_key": "instagram_reels_generate",
                "status": "failed_retryable",
                "error_code": "wikimedia_no_licensed_video",
                "attempts": 1,
                "updated_at": ts,
            },
            {
                "id": "fb-net-err-1",
                "owner_user_id": OWNER,
                "target_key": "facebook_news_generate",
                "status": "failed_retryable",
                "error_code": "gemini_network_error",
                "attempts": 1,
                "updated_at": ts,
            },
            {
                "id": "ig-completed-1",
                "owner_user_id": OWNER,
                "target_key": "instagram_reels_generate",
                "status": "dry_run_completed",
                "error_code": None,
                "attempts": 1,
                "updated_at": ts,
            },
        ]

    def test_today_real_rows_count_as_seven_and_allow_new_fb_and_ig_then_block_over_16(self):
        self.assertEqual(MAX_GEMINI_CALLS_PER_DAY, 16)
        self.assertEqual(MAX_FACEBOOK_CALLS_PER_ATTEMPT, 1)
        self.assertEqual(MAX_INSTAGRAM_CALLS_PER_ATTEMPT, 3)
        self.assertIn("publication_schedule_unsafe", PRE_CALL_ERROR_CODES)
        self.assertIn("gemini_budget_job_invalid", PRE_CALL_ERROR_CODES)
        self.assertNotIn("gemini_network_error", PRE_CALL_ERROR_CODES)
        self.assertNotIn("wikimedia_no_licensed_video", PRE_CALL_ERROR_CODES)

        ts = NOW.isoformat()
        rows = self._today_real_rows()

        # Verify exact base count = 7 by adding 8 units (2 IG + 2 FB = 8 => 7+8=15),
        # then a 1-unit FB call succeeds (total = 16), and a 17th unit is rejected.
        probe_rows = list(rows) + [
            {"id": "ig-fill-1", "owner_user_id": OWNER, "target_key": "instagram_reels_generate", "status": "dry_run_completed", "attempts": 1, "updated_at": ts},
            {"id": "ig-fill-2", "owner_user_id": OWNER, "target_key": "instagram_reels_generate", "status": "dry_run_completed", "attempts": 1, "updated_at": ts},
            {"id": "fb-fill-1", "owner_user_id": OWNER, "target_key": "facebook_news_generate", "status": "dry_run_completed", "attempts": 1, "updated_at": ts},
            {"id": "fb-fill-2", "owner_user_id": OWNER, "target_key": "facebook_news_generate", "status": "dry_run_completed", "attempts": 1, "updated_at": ts},
            {"id": "fb-16th", "owner_user_id": OWNER, "target_key": "facebook_news_generate", "status": "publishing", "attempts": 1, "updated_at": ts},
        ]
        # 7 (real rows) + 8 (fillers) + 1 (fb-16th) = 16 -> accepted
        GeminiCallBudget(_FakeBudgetRepo(probe_rows), now=NOW).reserve_call(OWNER, probe_rows[-1])

        # Adding one more FB job brings total to 17 -> rejected
        probe_rows.append({"id": "fb-17th", "owner_user_id": OWNER, "target_key": "facebook_news_generate", "status": "publishing", "attempts": 1, "updated_at": ts})
        with self.assertRaises(GeminiPermanentError) as caught:
            GeminiCallBudget(_FakeBudgetRepo(probe_rows), now=NOW).reserve_call(OWNER, probe_rows[-1])
        self.assertEqual(caught.exception.error_code, "gemini_daily_limit_reached")

        # Now test the exact requested sequence on today's 6 rows (7 units):
        # 1) New Facebook job (1 call) -> total 8 -> accepted
        fb_new = {
            "id": "fb-new-1",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "status": "publishing",
            "attempts": 1,
            "updated_at": ts,
        }
        rows.append(fb_new)
        budget = GeminiCallBudget(_FakeBudgetRepo(rows), now=NOW)
        budget.reserve_call(OWNER, fb_new)
        fb_new["status"] = "dry_run_completed"

        # 2) New Instagram job (3 calls) -> total 8 + 3 = 11 -> all 3 calls accepted
        ig_new = {
            "id": "ig-new-1",
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_generate",
            "status": "publishing",
            "attempts": 1,
            "updated_at": ts,
        }
        rows.append(ig_new)
        ig_budget = GeminiCallBudget(_FakeBudgetRepo(rows), now=NOW)
        ig_budget.reserve_call(OWNER, ig_new)
        ig_budget.reserve_call(OWNER, ig_new)
        ig_budget.reserve_call(OWNER, ig_new)
        ig_new["status"] = "dry_run_completed"

        # 3) Push to 16 (add 1 IG=3 and 2 FB=2 -> 11 + 5 = 16), then exceed 16 -> rejected
        rows.extend([
            {"id": "ig-extra-1", "owner_user_id": OWNER, "target_key": "instagram_reels_generate", "status": "dry_run_completed", "attempts": 1, "updated_at": ts},
            {"id": "fb-extra-1", "owner_user_id": OWNER, "target_key": "facebook_news_generate", "status": "dry_run_completed", "attempts": 1, "updated_at": ts},
            {"id": "fb-extra-2", "owner_user_id": OWNER, "target_key": "facebook_news_generate", "status": "dry_run_completed", "attempts": 1, "updated_at": ts},
        ])
        fb_over = {
            "id": "fb-over-17",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "status": "publishing",
            "attempts": 1,
            "updated_at": ts,
        }
        rows.append(fb_over)
        with self.assertRaises(GeminiPermanentError) as over_caught:
            GeminiCallBudget(_FakeBudgetRepo(rows), now=NOW).reserve_call(OWNER, fb_over)
        self.assertEqual(over_caught.exception.error_code, "gemini_daily_limit_reached")

    def test_pre_call_failure_with_multiple_attempts_counts_attempts_minus_one(self):
        ts = NOW.isoformat()
        # 2 attempts of IG with pre-call error -> max(0, 2 - 1) * 3 = 3 units (not 6)
        rows = [
            {
                "id": "ig-multi-1",
                "owner_user_id": OWNER,
                "target_key": "instagram_reels_generate",
                "status": "failed_retryable",
                "error_code": "publication_schedule_unsafe",
                "attempts": 2,
                "updated_at": ts,
            },
            # Add 4 more IG completed jobs (4 * 3 = 12) -> 3 + 12 = 15
            *[
                {
                    "id": f"ig-ok-{i}",
                    "owner_user_id": OWNER,
                    "target_key": "instagram_reels_generate",
                    "status": "dry_run_completed",
                    "attempts": 1,
                    "updated_at": ts,
                }
                for i in range(4)
            ],
            {
                "id": "fb-last",
                "owner_user_id": OWNER,
                "target_key": "facebook_news_generate",
                "status": "publishing",
                "attempts": 1,
                "updated_at": ts,
            },
        ]
        # 3 + 12 + 1 = 16 -> accepted
        GeminiCallBudget(_FakeBudgetRepo(rows), now=NOW).reserve_call(OWNER, rows[-1])


class GeminiFallbackModelTests(unittest.TestCase):
    def _current_job_repo(self):
        job = {
            "id": "job-fb-1",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "status": "publishing",
            "attempts": 1,
            "updated_at": NOW.isoformat(),
        }
        return _FakeBudgetRepo([job]), job

    def test_default_fallback_model_when_env_unset_or_empty(self):
        self.assertEqual(DEFAULT_PRIMARY_MODEL, "gemini-3.5-flash-lite")
        self.assertEqual(DEFAULT_FALLBACK_MODELS, ("gemini-3.8-flash",))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_FALLBACK_MODELS", None)
            self.assertEqual(_parse_fallback_models(None, "gemini-3.5-flash-lite"), ("gemini-3.8-flash",))
            # A primary of gemini-3.8-flash still gets the lighter model as its fallback.
            self.assertEqual(_parse_fallback_models(None, "gemini-3.8-flash"), ("gemini-3.5-flash-lite",))
        with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "   "}, clear=False):
            self.assertEqual(_parse_fallback_models(None, "gemini-3.5-flash-lite"), ("gemini-3.8-flash",))

        repo, job = self._current_job_repo()
        ok_payload = {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}
        session = _FakeGeminiSession([
            requests.Timeout("timed out"),
            _FakeResponse(status_code=200, payload=ok_payload),
        ])
        sleeps: list[float] = []
        with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": ""}, clear=False):
            os.environ.pop("GEMINI_MODEL", None)
            client = GeminiClient(
                api_key="test-key",
                session=session,
                budget=GeminiCallBudget(repo, now=NOW),
                sleep=sleeps.append,
            )
        result = client.generate_json(
            owner_user_id=OWNER,
            job=job,
            prompt="hello",
            response_schema={"type": "OBJECT"},
        )
        self.assertEqual(result, {"ok": True})
        self.assertIn("/models/gemini-3.5-flash-lite:generateContent", session.calls[0]["url"])
        self.assertIn("/models/gemini-3.8-flash:generateContent", session.calls[1]["url"])

    def test_fallback_disabled_with_none_case_insensitive(self):
        for raw_val in ("none", "NONE", "  None  "):
            with self.subTest(raw_val=raw_val):
                with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": raw_val}, clear=False):
                    self.assertEqual(_parse_fallback_models(None, "gemini-3.8-flash"), ())

        repo, job = self._current_job_repo()
        ok_payload = {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}
        session = _FakeGeminiSession([
            requests.Timeout("timed out"),
            _FakeResponse(status_code=200, payload=ok_payload),
        ])
        with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "None"}, clear=False):
            os.environ.pop("GEMINI_MODEL", None)
            client = GeminiClient(
                api_key="test-key",
                session=session,
                budget=GeminiCallBudget(repo, now=NOW),
                sleep=lambda _: None,
            )
        client.generate_json(
            owner_user_id=OWNER,
            job=job,
            prompt="hello",
            response_schema={"type": "OBJECT"},
        )
        self.assertIn("/models/gemini-3.5-flash-lite:generateContent", session.calls[0]["url"])
        self.assertIn("/models/gemini-3.5-flash-lite:generateContent", session.calls[1]["url"])

    def test_explicit_fallback_models_override_default(self):
        with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "gemini-2.5-flash-lite"}, clear=False):
            self.assertEqual(_parse_fallback_models(None, "gemini-3.8-flash"), ("gemini-2.5-flash-lite",))

    def test_runner_main_configures_warning_logging_when_unconfigured(self):
        root_logger = logging.getLogger()
        saved_handlers = list(root_logger.handlers)
        saved_level = root_logger.level
        try:
            for h in list(root_logger.handlers):
                root_logger.removeHandler(h)
            with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}, clear=False):
                # Triggers blocked exit early after logging setup
                with contextlib.redirect_stdout(io.StringIO()):
                    code = runner_main(["--mode", "scheduled"])
            self.assertEqual(code, 2)
            self.assertTrue(len(root_logger.handlers) >= 1)
            self.assertLessEqual(root_logger.level, logging.WARNING)
        finally:
            for h in list(root_logger.handlers):
                root_logger.removeHandler(h)
            for h in saved_handlers:
                root_logger.addHandler(h)
            root_logger.setLevel(saved_level)


class WikimediaSearchAndDiagnosticsTests(unittest.TestCase):
    def test_search_prepends_filetype_video_without_duplication_sets_limit_50_sorts_by_size_and_sends_ua(self):
        pages = [
            _make_wikimedia_page(
                title="File:Heavy.mp4",
                url="https://upload.wikimedia.org/wikipedia/commons/1/11/Heavy.mp4",
                size=12_000_000,
            ),
            _make_wikimedia_page(
                title="File:Light.mp4",
                url="https://upload.wikimedia.org/wikipedia/commons/2/22/Light.mp4",
                size=1_500_000,
            ),
            _make_wikimedia_page(
                title="File:Medium.mp4",
                url="https://upload.wikimedia.org/wikipedia/commons/3/33/Medium.mp4",
                size=4_000_000,
            ),
        ]
        session = _FakeWikimediaSession([
            _FakeResponse(status_code=200, payload={"query": {"pages": pages}}),
            _FakeResponse(status_code=200, payload={"query": {"pages": []}}),
            _FakeResponse(status_code=200, payload={"query": {"pages": []}}),
            _FakeResponse(
                status_code=200,
                url="https://upload.wikimedia.org/wikipedia/commons/2/22/Light.mp4",
                content=b"video-bytes",
                headers={"Content-Length": "11"},
            ),
        ])
        client = WikimediaCommonsClient(session=session)
        candidates = client.search_videos("rain clouds")

        # 1. gsrsearch starts with filetype:video, gsrlimit=50, descriptive User-Agent
        search_call = session.calls[0]
        self.assertEqual(search_call["params"]["gsrsearch"], "filetype:video rain clouds")
        self.assertEqual(search_call["params"]["gsrlimit"], 50)
        self.assertEqual(search_call["headers"]["User-Agent"], WIKIMEDIA_USER_AGENT)
        self.assertEqual(
            WIKIMEDIA_USER_AGENT,
            "HTStudioReels/1.0 (+https://github.com/karamtarawneh103-stack/ai-reels-automation)",
        )

        # 2. Candidates sorted ascending by size_bytes
        self.assertEqual([c.size_bytes for c in candidates], [1_500_000, 4_000_000, 12_000_000])

        # 3. Does not duplicate filetype:video if already present (case-insensitive)
        client.search_videos("filetype:video amman traffic", limit=999)
        self.assertEqual(session.calls[1]["params"]["gsrsearch"], "filetype:video amman traffic")
        self.assertEqual(session.calls[1]["params"]["gsrlimit"], 50)

        client.search_videos("FILETYPE:VIDEO desert sunset")
        self.assertEqual(session.calls[2]["params"]["gsrsearch"], "FILETYPE:VIDEO desert sunset")

        # 4. Download sends the same descriptive User-Agent
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "clip.mp4"
            client.download_video(candidates[0], dest)
            self.assertEqual(session.calls[3]["headers"]["User-Agent"], WIKIMEDIA_USER_AGENT)

    def test_download_tries_lightest_first_and_surfaces_errors_in_scene_fallbacks_manifest_and_summary(self):
        heavy = _make_candidate("heavy", 20_000_000)
        light = _make_candidate("light", 1_000_000)
        download_order: list[int] = []

        class _Client:
            def search_videos(self, query: str, limit: int = 50):
                if query.startswith("scene1"):
                    # Return unsorted to confirm download_wikimedia_only_scene_videos sorts ascending
                    return [heavy, light]
                if query.startswith("scene2"):
                    raise WikimediaError("wikimedia_search_http_4xx", retryable=False)
                if query.startswith("scene3"):
                    return [_make_candidate("faildl", 2_000_000)]
                return []

            def download_video(self, candidate: WikimediaVideoCandidate, destination: Path) -> str:
                download_order.append(candidate.size_bytes)
                if "faildl" in candidate.download_url:
                    raise WikimediaError("wikimedia_download_http_4xx", retryable=False)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(b"mp4-data")
                return str(destination)

        def _fake_bg(dest: str | Path, *, duration_seconds: float = 8.0) -> str:
            path = Path(dest)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"bg-mp4")
            return str(path)

        scenes = [
            {"heading": "1", "body": "a", "search_query": "scene1 city"},
            {"heading": "2", "body": "b", "search_query": "scene2 rain"},
            {"heading": "3", "body": "c", "search_query": "scene3 road"},
            {"heading": "4", "body": "d", "search_query": "scene4 empty"},
            {"heading": "5", "body": "e", "search_query": "scene5 empty"},
        ]

        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            assets = download_wikimedia_only_scene_videos(
                scenes,
                workdir,
                _Client(),
                background_generator=_fake_bg,
            )
            # Scene 1 downloaded lightest candidate first (1_000_000 before 20_000_000)
            self.assertEqual(download_order[0], 1_000_000)
            self.assertEqual(assets[0].candidate.size_bytes, 1_000_000)
            self.assertEqual(assets[0].wikimedia_candidate_count, 2)
            self.assertIsNone(assets[0].wikimedia_error_code)

            # Scene 2 recorded search WikimediaError code
            self.assertEqual(assets[1].fallback_type, "ffmpeg_gradient")
            self.assertEqual(assets[1].wikimedia_error_code, "wikimedia_search_http_4xx")
            self.assertEqual(assets[1].wikimedia_candidate_count, 0)

            # Scene 3 recorded download WikimediaError code and eligible candidate count
            self.assertEqual(assets[2].fallback_type, "ffmpeg_gradient")
            self.assertEqual(assets[2].wikimedia_error_code, "wikimedia_download_http_4xx")
            self.assertGreaterEqual(assets[2].wikimedia_candidate_count, 1)

            # Build manifest via generate_reel_artifact with stub voice/renderer
            class _Voice:
                def generate(self, text: str, output_path: Path) -> str:
                    output_path.write_bytes(b"mp3")
                    return str(output_path)

            class _Renderer:
                def render(self, *, workdir, scenes, clip_paths, voiceover_path, music_path, output_path):
                    output_path.write_bytes(b"final-mp4")
                    return {
                        "duration_sec": 30.0,
                        "width": 1080,
                        "height": 1920,
                        "size_bytes": 9,
                        "video_codec": "h264",
                        "audio_codec": "aac",
                    }

            script = {
                "script_id": "trend-test-1",
                "category": "weather",
                "topic": "طقس الأردن",
                "narration": "الْيَوْمَ جَوُّ الْأُرْدُنِّ مَاطِرٌ وَبَارِدٌ جِدّاً فِي عَمَّانَ وَالْكَرَكِ.",
                "caption": "طقس الأردن اليوم",
                "scenes": scenes,
            }
            artifact = generate_reel_artifact(
                workdir=workdir,
                script=script,
                video_assets=assets,
                voice_generator=_Voice(),
                renderer=_Renderer(),
            )
            manifest = json.loads((workdir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["scene_fallbacks"][0]["wikimedia_candidate_count"], 2)
            self.assertNotIn("wikimedia_error_code", manifest["scene_fallbacks"][0])
            self.assertEqual(manifest["scene_fallbacks"][1]["wikimedia_error_code"], "wikimedia_search_http_4xx")
            self.assertEqual(manifest["scene_fallbacks"][1]["wikimedia_candidate_count"], 0)
            self.assertEqual(manifest["scene_fallbacks"][2]["wikimedia_error_code"], "wikimedia_download_http_4xx")
            self.assertEqual(
                manifest["wikimedia_error_codes"],
                ["wikimedia_search_http_4xx", "wikimedia_download_http_4xx"],
            )
            self.assertEqual(artifact["wikimedia_error_codes"], manifest["wikimedia_error_codes"])

            # Verify _safe_handler_summary preserves valid unique codes up to 10 and filters invalid ones
            summary = _safe_handler_summary({
                "artifacts": [
                    {
                        **artifact,
                        "wikimedia_error_codes": [
                            "wikimedia_search_http_4xx",
                            "wikimedia_download_http_4xx",
                            "wikimedia_search_http_4xx",  # duplicate
                            "invalid code with spaces",   # invalid
                            *[f"code_{i}" for i in range(12)],  # exceeds 10 cap
                        ],
                    }
                ]
            })
            wm_codes = summary["artifacts"][0]["wikimedia_error_codes"]
            self.assertEqual(len(wm_codes), 10)
            self.assertEqual(wm_codes[0], "wikimedia_search_http_4xx")
            self.assertEqual(wm_codes[1], "wikimedia_download_http_4xx")
            self.assertNotIn("invalid code with spaces", wm_codes)


if __name__ == "__main__":
    unittest.main()
