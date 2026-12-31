from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from control_api.studio_repository import (
    InMemoryStudioRepository,
    SupabaseStudioRepository,
)
from workers.generators.facebook_news_generator import (
    FacebookNewsGenerator,
    SarayaArticle,
)
from workers.generators.gemini_client import (
    DEFAULT_TIMEOUT_SECONDS,
    GeminiCallBudget,
    GeminiClient,
    GeminiTransientError,
)
from workers.generators.instagram_reels_generator import (
    InstagramReelsGenerator,
    ReelArtifactError,
    WikimediaVideoCandidate,
)
from workers.runner import _safe_handler_summary
from workers.trends.radar import RadarTopic


OWNER = "11111111-1111-4111-8111-111111111111"
NOW = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
VALID_MP4_BYTES = (
    b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 180_000
)


class _FakeGeminiResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _SequencedGeminiSession:
    def __init__(self, outcomes: list[object]):
        self._outcomes = list(outcomes)
        self.calls: list[dict] = []

    def post(self, url: str, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})
        outcome = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _BudgetRepo:
    def __init__(self, job_id: str = "job-resilience-1", target_key: str = "facebook_news_generate"):
        self.rows = [{
            "id": job_id,
            "owner_user_id": OWNER,
            "target_key": target_key,
            "attempts": 1,
            "updated_at": NOW.isoformat(),
        }]

    def list_publish_jobs(self, owner_user_id: str, limit: int = 500):
        return [dict(r) for r in self.rows][:limit]


def _ok_gemini_payload(data: dict) -> dict:
    return {
        "candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [{"text": json.dumps(data, ensure_ascii=False)}]},
        }]
    }


class GeminiResilienceTests(unittest.TestCase):
    def test_default_timeout_is_75_seconds(self):
        self.assertEqual(DEFAULT_TIMEOUT_SECONDS, 75.0)
        session = _SequencedGeminiSession([_FakeGeminiResponse(200, _ok_gemini_payload({"ok": True}))])
        budget = GeminiCallBudget(_BudgetRepo(), now=NOW)
        client = GeminiClient(
            api_key="super-secret-api-key-999",
            model="gemini-2.5-flash",
            session=session,
            budget=budget,
            sleep=lambda _s: None,
        )
        result = client.generate_json(
            owner_user_id=OWNER,
            job={"id": "job-resilience-1", "target_key": "facebook_news_generate", "attempts": 1},
            prompt="hello",
            response_schema={"type": "OBJECT"},
        )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(session.calls[0]["kwargs"]["timeout"], 75.0)

    def test_retries_three_times_with_ascending_backoff_on_408_429_5xx_and_network(self):
        for label, outcome, expected_code in (
            ("network", OSError("raw-secret-socket-info"), "gemini_transport_error"),
            ("http_408", _FakeGeminiResponse(408, {}, text="SECRET_BODY_408"), "gemini_http_408"),
            ("http_429", _FakeGeminiResponse(429, {}, text="SECRET_BODY_429"), "gemini_quota_exceeded"),
            ("http_503", _FakeGeminiResponse(503, {}, text="SECRET_BODY_503"), "gemini_http_5xx"),
        ):
            with self.subTest(case=label):
                sleeps: list[float] = []
                session = _SequencedGeminiSession([outcome])
                budget = GeminiCallBudget(_BudgetRepo(), now=NOW)
                client = GeminiClient(
                    api_key="super-secret-api-key-999",
                    model="gemini-2.5-flash",
                    session=session,
                    budget=budget,
                    sleep=sleeps.append,
                )
                with self.assertLogs("workers.generators.gemini_client", level=logging.WARNING) as cm:
                    with self.assertRaises(GeminiTransientError) as caught:
                        client.generate_json(
                            owner_user_id=OWNER,
                            job={"id": "job-resilience-1", "target_key": "facebook_news_generate", "attempts": 1},
                            prompt="hello",
                            response_schema={"type": "OBJECT"},
                        )
                self.assertEqual(caught.exception.error_code, expected_code)
                self.assertTrue(caught.exception.retryable)
                self.assertEqual(len(session.calls), 3)
                self.assertEqual(sleeps, [10.0, 30.0])
                joined_logs = "\n".join(cm.output)
                self.assertNotIn("super-secret-api-key-999", joined_logs)
                self.assertNotIn("SECRET_BODY", joined_logs)
                self.assertNotIn("raw-secret-socket-info", joined_logs)
                if label == "network":
                    self.assertIn("OSError", joined_logs)
                else:
                    self.assertIn(str(outcome.status_code), joined_logs)

    def test_retry_recovery_counts_as_single_budget_call_and_uses_fallback_models(self):
        sleeps: list[float] = []
        session = _SequencedGeminiSession([
            OSError("temporary reset"),
            _FakeGeminiResponse(503, {}, text="temporary unavailable"),
            _FakeGeminiResponse(200, _ok_gemini_payload({"posts": ["ok"]})),
        ])
        budget = GeminiCallBudget(_BudgetRepo(), now=NOW)
        with (
            mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "gemini-2.5-flash-lite, gemini-2.0-flash"}),
            mock.patch.object(budget, "reserve_call", wraps=budget.reserve_call) as reserve_spy,
        ):
            client = GeminiClient(
                api_key="test-key",
                model="gemini-2.5-flash",
                session=session,
                budget=budget,
                sleep=sleeps.append,
            )
            result = client.generate_json(
                owner_user_id=OWNER,
                job={"id": "job-resilience-1", "target_key": "facebook_news_generate", "attempts": 1},
                prompt="hello",
                response_schema={"type": "OBJECT"},
            )
        self.assertEqual(result, {"posts": ["ok"]})
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(sleeps, [10.0, 30.0])
        self.assertIn("/models/gemini-2.5-flash:generateContent", session.calls[0]["url"])
        self.assertIn("/models/gemini-2.5-flash-lite:generateContent", session.calls[1]["url"])
        self.assertIn("/models/gemini-2.0-flash:generateContent", session.calls[2]["url"])
        # Confirm budget recorded only 1 call across all 3 retry attempts
        self.assertEqual(reserve_spy.call_count, 1)


class _FakeStorageBucket:
    def __init__(self, *, fail_upload: bool = False):
        self.fail_upload = fail_upload
        self.blobs: dict[str, bytes] = {}
        self.removed: list[str] = []

    def upload(self, path: str, data: bytes, file_options=None):
        if self.fail_upload:
            raise RuntimeError("storage unavailable")
        self.blobs[path] = data

    def remove(self, paths: list[str]):
        for path in paths:
            self.blobs.pop(path, None)
            self.removed.append(path)


class _FakeTableQuery:
    def __init__(self, rows: dict[str, dict], *, fail_insert: bool = False):
        self._rows = rows
        self._fail_insert = fail_insert
        self._op = None
        self._payload = None
        self._filters: dict[str, str] = {}

    def insert(self, row: dict):
        self._op = "insert"
        self._payload = dict(row)
        return self

    def select(self, *_args):
        if self._op is None:
            self._op = "select"
        return self

    def delete(self):
        self._op = "delete"
        return self

    def eq(self, col: str, val: str):
        self._filters[col] = val
        return self

    def limit(self, _n: int):
        return self

    def execute(self):
        class _Res:
            def __init__(self, data):
                self.data = data

        if self._op == "insert":
            if self._fail_insert:
                raise RuntimeError("db insert failed")
            self._rows[self._payload["id"]] = dict(self._payload)
            return _Res([{"id": self._payload["id"]}])
        if self._op == "delete":
            target_id = self._filters.get("id")
            if target_id and target_id in self._rows:
                del self._rows[target_id]
            return _Res([])
        if self._op == "select":
            target_id = self._filters.get("id")
            row = self._rows.get(target_id) if target_id else None
            return _Res([row] if row else [])
        return _Res([])


class _FakeSupabaseClient:
    def __init__(self, *, fail_upload: bool = False, fail_insert: bool = False):
        self.bucket = _FakeStorageBucket(fail_upload=fail_upload)
        self.rows: dict[str, dict] = {}
        self._fail_insert = fail_insert

        class _Storage:
            def __init__(self, bucket):
                self._bucket = bucket

            def from_(self, name: str):
                assert name == "studio-media"
                return self._bucket

        self.storage = _Storage(self.bucket)

    def table(self, name: str):
        assert name == "studio_media_assets"
        return _FakeTableQuery(self.rows, fail_insert=self._fail_insert)


class _FakeWikimedia:
    def search_videos(self, query: str, limit: int = 10):
        return [
            WikimediaVideoCandidate(
                title=f"File:{query.replace(' ', '_')}.webm",
                source_page_url="https://commons.wikimedia.org/wiki/File:clip.webm",
                download_url=f"https://upload.wikimedia.org/wikipedia/commons/a/ab/{query.replace(' ', '_')}.webm",
                mime_type="video/webm",
                size_bytes=128000,
                license_short_name="CC BY 4.0",
                license_url="https://creativecommons.org/licenses/by/4.0/",
                artist="Author",
                credit="Own work",
                description="desc",
            )
        ]

    def download_video(self, candidate, destination):
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"fake-webm")
        return str(destination)


class _FakeVoice:
    def generate(self, narration: str, output_path: Path):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"fake-audio" * 50)
        return str(output_path)


class _FakeRenderer:
    def render(self, *, workdir, scenes, clip_paths, voiceover_path, music_path, output_path):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(VALID_MP4_BYTES)
        return {
            "duration_sec": 28.5,
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
            "audio_codec": "aac",
            "size_bytes": Path(output_path).stat().st_size,
        }


def _ig_schedule_rows():
    return [{
        "id": "sched-ig-pub",
        "owner_user_id": OWNER,
        "platform": "instagram",
        "target_key": "instagram_reels_publish",
        "enabled": True,
        "status": "active",
        "execution_mode": "live",
        "require_approval": True,
        "timezone": "Asia/Amman",
        "schedule_slots": [{"local_time": "11:00", "weekdays": [0, 1, 2, 3, 4, 5, 6]}, {"local_time": "16:00", "weekdays": [0, 1, 2, 3, 4, 5, 6]}, {"local_time": "21:00", "weekdays": [0, 1, 2, 3, 4, 5, 6]}],
    }]


class MediaUploadAndRollbackTests(unittest.TestCase):
    def test_supabase_upload_media_asset_sets_metadata_and_rolls_back_on_db_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mp4 = Path(tmpdir) / "final_reel.mp4"
            mp4.write_bytes(VALID_MP4_BYTES)

            ok_client = _FakeSupabaseClient()
            repo = SupabaseStudioRepository(ok_client)
            asset = repo.upload_media_asset(
                OWNER,
                mp4,
                original_filename="ig-reel-01.mp4",
                duration_sec=28.5,
                width=1080,
                height=1920,
            )
            asset_id = asset["asset_id"]
            expected_path = f"{OWNER}/{asset_id}.mp4"
            self.assertIn(expected_path, ok_client.bucket.blobs)
            row = ok_client.rows[asset_id]
            self.assertEqual(row["storage_path"], expected_path)
            self.assertEqual(row["media_type"], "video")
            self.assertEqual(row["mime_type"], "video/mp4")
            self.assertEqual(row["status"], "ready")
            self.assertEqual(row["size_bytes"], len(VALID_MP4_BYTES))
            self.assertEqual(
                row["metadata"],
                {"properties": {"width": 1080, "height": 1920, "duration_sec": 28.5}},
            )

            repo.delete_media_asset(OWNER, asset_id, storage_path=expected_path)
            self.assertNotIn(asset_id, ok_client.rows)
            self.assertNotIn(expected_path, ok_client.bucket.blobs)

            failing_db_client = _FakeSupabaseClient(fail_insert=True)
            failing_repo = SupabaseStudioRepository(failing_db_client)
            with self.assertRaises(RuntimeError):
                failing_repo.upload_media_asset(
                    OWNER,
                    mp4,
                    duration_sec=28.5,
                    width=1080,
                    height=1920,
                )
            self.assertEqual(failing_db_client.bucket.blobs, {})
            self.assertEqual(len(failing_db_client.bucket.removed), 1)

    def test_instagram_generator_uploads_media_and_links_draft_and_payload_asset_id(self):
        repo = InMemoryStudioRepository()
        job = {
            "id": "ig-job-media-1",
            "target_key": "instagram_reels_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": _ig_schedule_rows(),
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = InstagramReelsGenerator(
                repository=repo,
                wikimedia_client=_FakeWikimedia(),
                voice_generator=_FakeVoice(),
                renderer=_FakeRenderer(),
                workdir_root=tmpdir,
            )
            result = gen.handle(OWNER, job)

        self.assertEqual(result["generated_count"], 3)
        drafts = repo.list_drafts(OWNER)
        self.assertEqual(len(drafts), 3)
        for draft in drafts:
            asset_id = draft["media_asset_id"]
            self.assertTrue(asset_id)
            self.assertEqual(draft["payload"]["media"]["asset_id"], asset_id)
            asset_row = repo.get_media_asset(OWNER, asset_id)
            self.assertIsNotNone(asset_row)
            self.assertEqual(asset_row["status"], "ready")
            self.assertEqual(asset_row["storage_path"], f"{OWNER}/{asset_id}.mp4")
            self.assertEqual(
                asset_row["metadata"]["properties"],
                {"width": 1080, "height": 1920, "duration_sec": 28.5},
            )
        for artifact in result["artifacts"]:
            self.assertTrue(artifact.get("media_asset_id"))

    def test_upload_failure_is_retryable_saves_zero_drafts_and_rolls_back_partial_uploads(self):
        repo = InMemoryStudioRepository()
        real_upload = repo.upload_media_asset
        upload_calls = 0

        def flaky_upload(*args, **kwargs):
            nonlocal upload_calls
            upload_calls += 1
            if upload_calls == 2:
                raise RuntimeError("storage timeout")
            return real_upload(*args, **kwargs)

        repo.upload_media_asset = flaky_upload
        job = {
            "id": "ig-job-upload-fail",
            "target_key": "instagram_reels_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": _ig_schedule_rows(),
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = InstagramReelsGenerator(
                repository=repo,
                wikimedia_client=_FakeWikimedia(),
                voice_generator=_FakeVoice(),
                renderer=_FakeRenderer(),
                workdir_root=tmpdir,
            )
            with self.assertRaises(ReelArtifactError) as caught:
                gen.handle(OWNER, job)

        self.assertEqual(caught.exception.error_code, "instagram_media_upload_failed")
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(repo.list_drafts(OWNER), [])
        self.assertEqual(repo._media_assets, {})
        self.assertEqual(repo._media_blobs, {})

    def test_draft_save_failure_rolls_back_uploaded_storage_and_media_rows(self):
        repo = InMemoryStudioRepository()

        def failing_save_draft(*args, **kwargs):
            raise RuntimeError("rpc save_studio_draft failed")

        repo.save_draft = failing_save_draft
        job = {
            "id": "ig-job-save-fail",
            "target_key": "instagram_reels_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": _ig_schedule_rows(),
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = InstagramReelsGenerator(
                repository=repo,
                wikimedia_client=_FakeWikimedia(),
                voice_generator=_FakeVoice(),
                renderer=_FakeRenderer(),
                workdir_root=tmpdir,
            )
            with self.assertRaises(ReelArtifactError) as caught:
                gen.handle(OWNER, job)

        self.assertEqual(caught.exception.error_code, "instagram_draft_save_failed")
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(repo._media_assets, {})
        self.assertEqual(repo._media_blobs, {})


class ResultTransparencyTests(unittest.TestCase):
    def test_safe_handler_summary_preserves_artifact_transparency_and_trend_fields(self):
        raw = {
            "generated_count": 3,
            "draft_ids": ["d1", "d2", "d3"],
            "trend_error_code": "gemini_transport_error",
            "radar_topics": [
                {"title": "كتلة هوائية"},
                {"title": "شتاء"},
                {"title": "راتب التقاعد"},
                {"title": "أسعار المحروقات"},
                {"title": "التعليم العالي"},
                {"title": "سادس يجب تجاهله"},
            ],
            "artifacts": [{
                "script_id": "trend-01",
                "script_source": "offline_bank",
                "fallback_scene_count": 3,
                "fallback_types": ["first_two_words", "ffmpeg_gradient"],
                "media_asset_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "duration_sec": 28.5,
                "width": 1080,
                "height": 1920,
                "size_bytes": 180024,
                "secret_ignored": "never-pass-through",
            }],
        }
        summary = _safe_handler_summary(raw)
        self.assertEqual(summary["trend_error_code"], "gemini_transport_error")
        self.assertEqual(
            summary["radar_topics"],
            ["كتلة هوائية", "شتاء", "راتب التقاعد", "أسعار المحروقات", "التعليم العالي"],
        )
        art = summary["artifacts"][0]
        self.assertEqual(art["script_source"], "offline_bank")
        self.assertEqual(art["fallback_scene_count"], 3)
        self.assertEqual(art["fallback_types"], ["first_two_words", "ffmpeg_gradient"])
        self.assertEqual(art["media_asset_id"], "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
        self.assertNotIn("secret_ignored", art)

    def test_instagram_generator_surfaces_trend_error_code_on_gemini_failure(self):
        repo = InMemoryStudioRepository()

        class _FailingRadar:
            def fetch_topics(self):
                return [
                    RadarTopic(
                        topic_id="t1",
                        query="كتلة هوائية",
                        score=10000,
                        approx_traffic=10000,
                        kind="weather",
                        evidence=({"title": "خبر", "snippet": "تفاصيل", "url": "https://example.com/a", "source": "عمون"},),
                        sensitive=False,
                    )
                ]

        class _FailingGemini:
            def generate_json(self, **_kwargs):
                raise GeminiTransientError("gemini_transport_error")

        job = {
            "id": "ig-job-trend-err",
            "target_key": "instagram_reels_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": _ig_schedule_rows(),
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = InstagramReelsGenerator(
                repository=repo,
                wikimedia_client=_FakeWikimedia(),
                voice_generator=_FakeVoice(),
                renderer=_FakeRenderer(),
                workdir_root=tmpdir,
                gemini_client=_FailingGemini(),
                trend_radar=_FailingRadar(),
            )
            result = gen.handle(OWNER, job)

        self.assertEqual(result["trend_error_code"], "gemini_transport_error")
        self.assertEqual(result["radar_topics"][0]["query"], "كتلة هوائية")
        summary = _safe_handler_summary(result)
        self.assertEqual(summary["trend_error_code"], "gemini_transport_error")
        self.assertEqual(summary["radar_topics"], ["كتلة هوائية"])

    def test_facebook_generator_surfaces_trend_error_code_on_radar_fetch_failure(self):
        repo = InMemoryStudioRepository()

        class _BrokenRadar:
            def fetch_topics(self):
                raise RuntimeError("rss down")

        class _FakeSaraya:
            def fetch_recent_articles(self, limit=12):
                return [
                    SarayaArticle(
                        title="الأرصاد الجوية تحذر من منخفض جوي عميق يؤثر على المملكة غداً",
                        url="https://www.sarayanews.com/article/101",
                        summary="أعلنت دائرة الأرصاد الجوية عن اقتراب منخفض جوي عميق مصحوب بأمطار غزيرة وانخفاض ملموس على درجات الحرارة في مختلف محافظات المملكة الأردنية.",
                        body="أعلنت دائرة الأرصاد الجوية الأردنية اليوم أن المملكة ستتأثر غداً بمنخفض جوي عميق يؤدي إلى هطول أمطار غزيرة في الشمال والوسط وامتدادها نحو الجنوب، مع تحذيرات واضحة من تشكل السيول في الأودية والمناطق المنخفضة.",
                        published_at=NOW.isoformat(),
                    ),
                    SarayaArticle(
                        title="الضمان الاجتماعي يوضح مواعيد صرف الرواتب التقاعدية لهذا الشهر",
                        url="https://www.sarayanews.com/article/102",
                        summary="أوضحت المؤسسة العامة للضمان الاجتماعي المواعيد الرسمية لتحويل الرواتب التقاعدية إلى البنوك المحلية وتفاصيل التحديثات الإلكترونية للمشتركين.",
                        body="أصدرت المؤسسة العامة للضمان الاجتماعي بياناً تفصيلياً حول موعد تحويل الرواتب التقاعدية لهذا الشهر، مؤكدة أن الصرف سيتم عبر جميع البنوك المعتمدة في المملكة مع تفعيل خدمات الاستعلام الفوري عبر التطبيق الرسمي.",
                        published_at=NOW.isoformat(),
                    ),
                ]

        class _FakeGemini:
            def generate_json(self, **_kwargs):
                return {
                    "posts": [
                        {
                            "title": "الأرصاد تحذر من منخفض جوي غداً",
                            "hook": "الصوبة رح ترجع تشتغل بكرا!",
                            "message": "أعلنت دائرة الأرصاد الجوية عن منخفض جوي عميق وأمطار غزيرة في الشمال والوسط والجنوب مع تحذيرات من تشكل السيول في الأودية، ما يجعل الغد غير مناسب للمشاوير. الأفضل البقاء في البيت دافئين مع كوب شاي! هل أنتم مستعدون للبرد أم ما زلتم بالملابس الخفيفة؟",
                            "closing_question": "هل أنتم مستعدون للبرد أم ما زلتم بالملابس الخفيفة؟",
                            "tone": "funny",
                            "style": "خبر بتعليق طريف",
                            "hashtags": ["#الأردن", "#الطقس"],
                            "source_url": "https://www.sarayanews.com/article/101",
                        },
                        {
                            "title": "الضمان يوضح موعد رواتب التقاعد",
                            "hook": "موعد صرف رواتب التقاعد!",
                            "message": "المؤسسة العامة للضمان الاجتماعي أوضحت إن الرواتب التقاعدية رح تتحول للبنوك المعتمدة بالموعد المحدد مع تفعيل الاستعلام الفوري عبر التطبيق الرسمي، يعني كل واحد بقدر يرتب أموره من بدري بدون مفاجآت. جربتوا خدمة الاستعلام بالتطبيق الجديد؟",
                            "closing_question": "جربتوا خدمة الاستعلام بالتطبيق الجديد؟",
                            "tone": "serious",
                            "style": "سؤال اليوم عن الترند",
                            "hashtags": ["#الأردن", "#الضمان"],
                            "source_url": "https://www.sarayanews.com/article/102",
                        },
                    ]
                }

        job = {
            "id": "fb-job-trend-err",
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": [{
                "id": "sched-fb-pub",
                "owner_user_id": OWNER,
                "platform": "facebook",
                "target_key": "facebook_news_publish",
                "enabled": True,
        "status": "active",
                "execution_mode": "live",
        "require_approval": True,
                "timezone": "Asia/Amman",
                "schedule_slots": [{"local_time": "12:00", "weekdays": [0, 1, 2, 3, 4, 5, 6]}, {"local_time": "20:00", "weekdays": [0, 1, 2, 3, 4, 5, 6]}],
            }],
        }
        gen = FacebookNewsGenerator(
            repository=repo,
            gemini_client=_FakeGemini(),
            source_fetcher=_FakeSaraya(),
            trend_radar=_BrokenRadar(),
        )
        result = gen.handle(OWNER, job)
        self.assertEqual(result["source_mode"], "saraya")
        self.assertEqual(result["trend_error_code"], "trend_radar_fetch_failed")
        summary = _safe_handler_summary(result)
        self.assertEqual(summary["trend_error_code"], "trend_radar_fetch_failed")


if __name__ == "__main__":
    unittest.main()
