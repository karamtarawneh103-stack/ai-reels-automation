from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from workers.generators.facebook_news_generator import (
    FACEBOOK_MAX_OUTPUT_TOKENS,
    FacebookNewsGenerator,
    SarayaArticle,
    build_facebook_news_prompt,
    build_facebook_trend_prompt,
    validate_hashtags,
)
from workers.generators.gemini_client import (
    DEFAULT_FALLBACK_MODELS,
    DEFAULT_PRIMARY_MODEL,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_INSTAGRAM_CALLS_PER_ATTEMPT,
    MAX_OUTPUT_TOKENS,
    RETRY_BACKOFF_SECONDS,
    GeminiCallBudget,
    GeminiClient,
    GeminiPermanentError,
    _thinking_config_for_model,
)
from workers.generators.instagram_reels_generator import (
    GENERAL_FALLBACK_QUERIES,
    INSTAGRAM_MAX_OUTPUT_TOKENS,
    WEATHER_FALLBACK_QUERIES,
    InstagramReelsGenerator,
    ReelArtifactError,
    WikimediaVideoAsset,
    WikimediaVideoCandidate,
    _scene_fallback_queries,
    build_trend_reel_script_prompt,
    download_wikimedia_only_scene_videos,
    generate_reel_artifact,
    strip_arabic_tashkeel,
    validate_trend_reel_script,
)
from workers.generators.offline_reel_scripts import (
    OFFLINE_SCRIPT_BANK,
    tashkeel_ratio,
)
from workers.runner import _safe_handler_summary
from workers.trends.radar import RadarTopic


OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
VALID_MP4_BYTES = (
    b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 160_000
)
TASHKEEL_RE = re.compile(r"[\u064B-\u065F\u0670\u06D6-\u06ED]")


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("invalid json body")
        return self._payload


class _SequencedSession:
    def __init__(self, outcomes: list[object]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict] = []

    def post(self, url: str, *, headers=None, json=None, timeout=None, allow_redirects=None):
        self.calls.append({
            "url": url,
            "headers": dict(headers or {}),
            "json": json,
            "timeout": timeout,
            "allow_redirects": allow_redirects,
        })
        item = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(item, Exception):
            raise item
        return item


class _BudgetRepo:
    def __init__(self, job_id: str = "job-14-1", target_key: str = "facebook_news_generate") -> None:
        self.rows = [{
            "id": job_id,
            "owner_user_id": OWNER,
            "target_key": target_key,
            "attempts": 1,
            "updated_at": NOW.isoformat(),
        }]

    def list_publish_jobs(self, owner_user_id: str, limit: int = 500) -> list[dict]:
        return [dict(row) for row in self.rows][:limit]


def _ok_payload(data: dict) -> dict:
    return {
        "candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [{"text": json.dumps(data, ensure_ascii=False)}]},
        }]
    }


def _make_topic(idx: int = 1, query: str = "كتلة هوائية", kind: str = "weather") -> RadarTopic:
    return RadarTopic(
        topic_id=f"topic-{idx}",
        query=query,
        score=10000 - idx * 100,
        approx_traffic=10000,
        kind=kind,
        evidence=({
            "title": f"خبر مهم عن {query} في الأردن اليوم",
            "snippet": f"تفاصيل كاملة حول {query} وتأثيرها اليومي على المواطنين في عمان.",
            "url": f"https://example.com/news/{idx}",
            "source": "المملكة",
        },),
        sensitive=False,
    )


def _valid_trend_script_raw(*, tone: str = "funny", with_tashkeel: bool = False) -> dict:
    if with_tashkeel:
        narration = (
            "الْيَوْمَ الصُّبْحُ الْجَوُّ فِي عَمَّانَ بَارِدٌ جِدًّا وَالصُّوبَةُ رَجَعَتْ تَشْتَغِلُ مِنْ جَدِيدٍ. "
            "كُلُّ وَاحِدٍ فِينَا طَلَّعَ الْجَاكِيتَ الثَّقِيلَ قَبْلَ مَا يِطْلَعْ عَلى الشُّغُلِ الصُّبْحَ، "
            "وَالنَّاسُ بِالشَّارِعِ كُلُّهَا مَاشْيَةٌ بِسُرْعَةٍ مِنْ شِدَّةِ الْبَرْدِ وَالْهَوَا الْبَارِدِ. "
            "يَعْنِي بِصَرَاحَةٍ هَذَا الْجَوُّ بِدُّهْ كَاسَةَ شَايٍ سُخْنَةٍ بِالْبَيْتِ وَبَسْ. "
            "اِنْتُوا شَغَّلْتُوا الصُّوبَةَ الْيَوْمَ وَلَّا لِسَّهْ صَامِدِينَ؟"
        )
        heading0 = "الْجَوُّ بَارِدٌ الْيَوْمَ فِي عَمَّانَ"
        body_text = "النَّاسُ طَلَّعَتِ الْجَاكِيتَ الثَّقِيلَ الصُّبْحَ بِسَبَبِ الْبَرْدِ"
        caption = "الْجَوُّ بَارِدٌ الْيَوْمَ. اِنْتُوا شَغَّلْتُوا الصُّوبَةَ الْيَوْمَ وَلَّا لِسَّهْ صَامِدِينَ؟\nالمصدر: المملكة"
        hashtags = ["كُتْلَة_هَوَائِيَّة", "الْأُرْدُنّ", "طَقْس"]
        closing_q = "اِنْتُوا شَغَّلْتُوا الصُّوبَةَ الْيَوْمَ وَلَّا لِسَّهْ صَامِدِينَ؟"
    else:
        narration = (
            "اليوم الصبح الجو في عمان بارد جدا والصوبة رجعت تشتغل من جديد. "
            "كل واحد فينا طلع الجاكيت الثقيل قبل ما يطلع على الشغل الصبح، "
            "والناس بالشارع كلها ماشية بسرعة من شدة البرد والهواء البارد. "
            "يعني بصراحة هذا الجو بده كاسة شاي سخنة بالبيت وبس. "
            "انتوا شغلتوا الصوبة اليوم ولا لسه صامدين؟"
        )
        heading0 = "الجو بارد اليوم في عمان"
        body_text = "الناس طلعت الجاكيت الثقيل الصبح بسبب البرد"
        caption = "الجو بارد اليوم. انتوا شغلتوا الصوبة اليوم ولا لسه صامدين؟\nالمصدر: المملكة"
        hashtags = ["كتلة_هوائية", "الأردن", "طقس"]
        closing_q = "انتوا شغلتوا الصوبة اليوم ولا لسه صامدين؟"

    return {
        "topic": "كتلة هوائية في الأردن",
        "tone": tone,
        "hook": heading0,
        "narration": narration,
        "closing_question": closing_q,
        "caption": caption,
        "hashtags": hashtags,
        "scenes": [
            {"heading": heading0, "body": body_text, "search_query": "rain street"},
            {"heading": "بداية البرد" if not with_tashkeel else "بِدَايَةُ الْبَرْدِ", "body": body_text, "search_query": "winter coat"},
            {"heading": "الشوارع اليوم" if not with_tashkeel else "الشَّوَارِعُ الْيَوْمَ", "body": body_text, "search_query": "city traffic"},
            {"heading": "وقت الشاي" if not with_tashkeel else "وَقْتُ الشَّايِ", "body": body_text, "search_query": "hot tea cup"},
            {"heading": "سؤال اليوم" if not with_tashkeel else "سُؤَالُ الْيَوْمِ", "body": body_text, "search_query": "warm living room"},
        ],
    }


class GeminiModelOrderAndThinkingTests(unittest.TestCase):
    def test_defaults_timeout_backoff_and_output_tokens(self):
        self.assertEqual(DEFAULT_PRIMARY_MODEL, "gemini-3.5-flash-lite")
        self.assertEqual(DEFAULT_FALLBACK_MODELS, ("gemini-3.8-flash",))
        self.assertEqual(DEFAULT_TIMEOUT_SECONDS, 75.0)
        self.assertEqual(RETRY_BACKOFF_SECONDS, (10.0, 30.0))
        self.assertEqual(MAX_OUTPUT_TOKENS, 4096)
        self.assertEqual(FACEBOOK_MAX_OUTPUT_TOKENS, 3072)
        self.assertEqual(INSTAGRAM_MAX_OUTPUT_TOKENS, 2048)

    def test_attempt_rotation_primary_fallback_primary_and_thinking_levels(self):
        sleeps: list[float] = []
        session = _SequencedSession([
            _FakeResponse(503, {}),
            _FakeResponse(503, {}),
            _FakeResponse(200, _ok_payload({"ok": True})),
        ])
        budget = GeminiCallBudget(_BudgetRepo(), now=NOW)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_MODEL", None)
            os.environ.pop("GEMINI_FALLBACK_MODELS", None)
            client = GeminiClient(
                api_key="secret-api-key-xyz",
                session=session,
                budget=budget,
                sleep=sleeps.append,
            )
            result = client.generate_json(
                owner_user_id=OWNER,
                job={"id": "job-14-1", "target_key": "facebook_news_generate", "attempts": 1},
                prompt="hello",
                response_schema={"type": "OBJECT"},
                max_output_tokens=3072,
            )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(sleeps, [10.0, 30.0])
        self.assertEqual(len(session.calls), 3)
        self.assertIn("/models/gemini-3.5-flash-lite:generateContent", session.calls[0]["url"])
        self.assertIn("/models/gemini-3.8-flash:generateContent", session.calls[1]["url"])
        self.assertIn("/models/gemini-3.5-flash-lite:generateContent", session.calls[2]["url"])
        self.assertEqual(session.calls[0]["timeout"], 75.0)
        self.assertEqual(
            session.calls[0]["json"]["generationConfig"]["thinkingConfig"],
            {"thinkingLevel": "MINIMAL"},
        )
        self.assertEqual(
            session.calls[1]["json"]["generationConfig"]["thinkingConfig"],
            {"thinkingLevel": "LOW"},
        )
        self.assertEqual(
            session.calls[2]["json"]["generationConfig"]["thinkingConfig"],
            {"thinkingLevel": "MINIMAL"},
        )

    def test_thinking_config_omitted_for_other_models(self):
        self.assertEqual(_thinking_config_for_model("gemini-3.5-flash-lite"), {"thinkingLevel": "MINIMAL"})
        self.assertEqual(_thinking_config_for_model("gemini-3.8-flash"), {"thinkingLevel": "LOW"})
        self.assertIsNone(_thinking_config_for_model("gemini-2.5-flash"))
        self.assertIsNone(_thinking_config_for_model("gemini-2.0-flash"))

        session = _SequencedSession([_FakeResponse(200, _ok_payload({"ok": True}))])
        client = GeminiClient(
            api_key="test-key",
            model="gemini-2.5-flash",
            fallback_models="none",
            session=session,
            budget=GeminiCallBudget(_BudgetRepo(), now=NOW),
            sleep=lambda _: None,
        )
        client.generate_json(
            owner_user_id=OWNER,
            job={"id": "job-14-1", "target_key": "facebook_news_generate", "attempts": 1},
            prompt="hello",
            response_schema={"type": "OBJECT"},
        )
        self.assertNotIn("thinkingConfig", session.calls[0]["json"]["generationConfig"])

    def test_truncated_empty_and_invalid_json_retried_within_same_call_without_extra_budget(self):
        cases = [
            (
                "max_tokens",
                _FakeResponse(200, {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": '{"a":'}]}}]}),
                "gemini_output_truncated",
                "MAX_TOKENS",
            ),
            (
                "empty_candidates",
                _FakeResponse(200, {"candidates": []}),
                "gemini_empty_response",
                "NONE",
            ),
            (
                "empty_text",
                _FakeResponse(200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "   "}]}}]}),
                "gemini_empty_response",
                "STOP",
            ),
            (
                "invalid_json",
                _FakeResponse(200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "SECRET_RAW_BODY_NOT_JSON"}]}}]}),
                "gemini_invalid_json",
                "STOP",
            ),
        ]
        for label, bad_resp, expected_code, expected_finish in cases:
            with self.subTest(case=label):
                sleeps: list[float] = []
                session = _SequencedSession([bad_resp])
                budget = GeminiCallBudget(_BudgetRepo(), now=NOW)
                with mock.patch.object(budget, "reserve_call", wraps=budget.reserve_call) as reserve_spy:
                    client = GeminiClient(
                        api_key="SUPER_SECRET_KEY_123",
                        session=session,
                        budget=budget,
                        sleep=sleeps.append,
                    )
                    with self.assertLogs("workers.generators.gemini_client", level=logging.WARNING) as cm:
                        with self.assertRaises(GeminiPermanentError) as caught:
                            client.generate_json(
                                owner_user_id=OWNER,
                                job={"id": "job-14-1", "target_key": "facebook_news_generate", "attempts": 1},
                                prompt="SUPER_SECRET_PROMPT_XYZ",
                                response_schema={"type": "OBJECT"},
                            )
                self.assertEqual(caught.exception.error_code, expected_code)
                self.assertEqual(len(session.calls), 3)
                self.assertEqual(sleeps, [10.0, 30.0])
                self.assertEqual(reserve_spy.call_count, 1)
                logs = "\n".join(cm.output)
                self.assertIn(expected_finish, logs)
                self.assertIn("gemini-3.5-flash-lite", logs)
                self.assertNotIn("SUPER_SECRET_KEY_123", logs)
                self.assertNotIn("SUPER_SECRET_PROMPT_XYZ", logs)
                self.assertNotIn("SECRET_RAW_BODY_NOT_JSON", logs)

    def test_max_tokens_recovers_on_fallback_attempt(self):
        sleeps: list[float] = []
        session = _SequencedSession([
            _FakeResponse(200, {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{bad"}]}}]}),
            _FakeResponse(200, _ok_payload({"recovered": True})),
        ])
        budget = GeminiCallBudget(_BudgetRepo(), now=NOW)
        with mock.patch.object(budget, "reserve_call", wraps=budget.reserve_call) as reserve_spy:
            client = GeminiClient(
                api_key="key",
                session=session,
                budget=budget,
                sleep=sleeps.append,
            )
            result = client.generate_json(
                owner_user_id=OWNER,
                job={"id": "job-14-1", "target_key": "facebook_news_generate", "attempts": 1},
                prompt="hello",
                response_schema={"type": "OBJECT"},
            )
        self.assertEqual(result, {"recovered": True})
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(sleeps, [10.0])
        self.assertEqual(reserve_spy.call_count, 1)

    def test_safety_and_recitation_are_never_retried(self):
        for finish_reason, expected_code in (
            ("SAFETY", "gemini_safety_finish"),
            ("RECITATION", "gemini_recitation_finish"),
        ):
            with self.subTest(finish_reason=finish_reason):
                sleeps: list[float] = []
                session = _SequencedSession([
                    _FakeResponse(200, {"candidates": [{"finishReason": finish_reason}]}),
                    _FakeResponse(200, _ok_payload({"should_not_run": True})),
                ])
                client = GeminiClient(
                    api_key="key",
                    session=session,
                    budget=GeminiCallBudget(_BudgetRepo(), now=NOW),
                    sleep=sleeps.append,
                )
                with self.assertRaises(GeminiPermanentError) as caught:
                    client.generate_json(
                        owner_user_id=OWNER,
                        job={"id": "job-14-1", "target_key": "facebook_news_generate", "attempts": 1},
                        prompt="hello",
                        response_schema={"type": "OBJECT"},
                    )
                self.assertEqual(caught.exception.error_code, expected_code)
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(sleeps, [])


class TrendLoopAndSummaryTests(unittest.TestCase):
    def test_instagram_trend_loop_stops_after_three_calls_and_reports_first_error_and_unique_codes(self):
        class _Radar:
            def fetch_topics(self):
                return [_make_topic(i, f"موضوع رقم {i}") for i in range(1, 6)]

        class _Gemini:
            def __init__(self) -> None:
                self.calls: list[int] = []
                self._errors = [
                    GeminiPermanentError("gemini_output_truncated"),
                    GeminiPermanentError("gemini_invalid_json"),
                    GeminiPermanentError("gemini_output_truncated"),
                    GeminiPermanentError("gemini_duplicate_call_for_attempt"),
                ]

            def generate_json(self, **kwargs):
                self.calls.append(kwargs.get("max_output_tokens"))
                raise self._errors[len(self.calls) - 1]

        gemini = _Gemini()
        gen = InstagramReelsGenerator(
            repository=mock.MagicMock(),
            wikimedia_client=mock.MagicMock(),
            voice_generator=mock.MagicMock(),
            renderer=mock.MagicMock(),
            gemini_client=gemini,
            trend_radar=_Radar(),
        )
        scripts, _radar_summary, first_error, all_errors = gen._generate_trend_scripts(
            OWNER,
            {"id": "job-ig-1", "target_key": "instagram_reels_generate", "attempts": 1},
            [],
            [],
            max_scripts=3,
        )
        self.assertEqual(scripts, [])
        self.assertEqual(len(gemini.calls), MAX_INSTAGRAM_CALLS_PER_ATTEMPT)
        self.assertEqual(gemini.calls, [2048, 2048, 2048])
        self.assertEqual(first_error, "gemini_output_truncated")
        self.assertEqual(all_errors, ["gemini_output_truncated", "gemini_invalid_json"])
        self.assertNotIn("gemini_duplicate_call_for_attempt", all_errors)

    def test_facebook_generator_requests_3072_tokens_and_reports_trend_error_codes(self):
        seen_tokens: list[int] = []

        class _FakeRepo:
            def list_drafts(self, owner):
                return []

            def list_content_history(self, owner, limit=500):
                return []

            def save_draft(self, owner, draft):
                return dict(draft)

        class _BrokenRadar:
            def fetch_topics(self):
                raise RuntimeError("rss error")

        class _Saraya:
            def fetch_recent_articles(self, limit=12):
                return [
                    SarayaArticle(
                        title="الأرصاد الجوية تحذر من منخفض جوي عميق يؤثر على المملكة غداً",
                        url="https://www.sarayanews.com/article/201",
                        summary="أعلنت دائرة الأرصاد الجوية عن منخفض جوي عميق مصحوب بأمطار غزيرة وانخفاض ملموس على درجات الحرارة في مختلف محافظات المملكة.",
                        body="أعلنت دائرة الأرصاد الجوية الأردنية اليوم أن المملكة ستتأثر غداً بمنخفض جوي عميق يؤدي إلى هطول أمطار غزيرة في الشمال والوسط وامتدادها نحو الجنوب، مع تحذيرات واضحة من تشكل السيول.",
                    ),
                ]

        class _Gemini:
            def generate_json(self, **kwargs):
                seen_tokens.append(kwargs.get("max_output_tokens"))
                return {
                    "posts": [{
                        "title": "الأرصاد تحذر من منخفض جوي غداً",
                        "hook": "الصوبة رح ترجع تشتغل بكرا!",
                        "message": "دائرة الأرصاد أعلنت عن منخفض جوي عميق وأمطار غزيرة بالشمال والوسط والجنوب مع تحذيرات من السيول بالأودية، يعني بكرا مش جو مشاوير نهائياً. جاهزين للبرد ولا لسه؟",
                        "closing_question": "جاهزين للبرد ولا لسه؟",
                        "tone": "funny",
                        "style": "خبر بتعليق طريف",
                        "hashtags": ["طقس_الأردن", "الأردن"],
                        "source_url": "https://www.sarayanews.com/article/201",
                    }]
                }

        job = {
            "id": "fb-job-3072",
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": [{
                "id": "sched-fb",
                "owner_user_id": OWNER,
                "platform": "facebook",
                "target_key": "facebook_news_publish",
                "enabled": True,
                "execution_mode": "live",
                "require_approval": True,
                "timezone": "Asia/Amman",
                "schedule_slots": [{"local_time": "12:00", "weekdays": [0, 1, 2, 3, 4, 5, 6]}],
            }],
        }
        gen = FacebookNewsGenerator(
            repository=_FakeRepo(),
            gemini_client=_Gemini(),
            source_fetcher=_Saraya(),
            trend_radar=_BrokenRadar(),
        )
        res = gen.handle(OWNER, job)
        self.assertEqual(seen_tokens, [3072])
        self.assertEqual(res["trend_error_code"], "trend_radar_fetch_failed")
        self.assertEqual(res["trend_error_codes"], ["trend_radar_fetch_failed"])

    def test_safe_handler_summary_exposes_trend_error_codes_and_trend_script_count(self):
        summary = _safe_handler_summary({
            "trend_script_count": 2,
            "trend_error_code": "gemini_output_truncated",
            "trend_error_codes": [
                "gemini_output_truncated",
                "gemini_invalid_json",
                "gemini_output_truncated",
                "bad code with spaces",
                "code_3",
                "code_4",
                "code_5",
                "code_6_should_drop",
            ],
        })
        self.assertEqual(summary["trend_script_count"], 2)
        self.assertEqual(summary["trend_error_code"], "gemini_output_truncated")
        self.assertEqual(
            summary["trend_error_codes"],
            ["gemini_output_truncated", "gemini_invalid_json", "code_3", "code_4", "code_5"],
        )


class HashtagsTashkeelAndBackgroundTests(unittest.TestCase):
    def test_prompts_require_short_first_hashtag_and_concrete_english_search_query_and_funny_no_tashkeel(self):
        topic = _make_topic()
        fb_prompt = build_facebook_trend_prompt([topic])
        fb_news_prompt = build_facebook_news_prompt([
            SarayaArticle(title="عنوان خبر طويل للتجربة", url="https://www.sarayanews.com/article/1", summary="ملخص", body="نص")
        ])
        ig_prompt = build_trend_reel_script_prompt(topic)

        for prompt in (fb_prompt, fb_news_prompt, ig_prompt):
            self.assertIn("الوسم الأول اسم الموضوع في كلمة إلى ثلاث كلمات", prompt)
            self.assertNotIn("أولها عبارة الترند نفسها", prompt)

        self.assertIn("بلا تشكيل نهائياً", ig_prompt)
        self.assertIn("1 إلى 3 كلمات", ig_prompt)
        self.assertIn("old man walking", ig_prompt)

    def test_validate_hashtags_drops_overlong_tags_without_failing(self):
        kept = validate_hashtags([
            "أربع_كلمات_في_وسم_واحد",
            "وسم_طويل_جداً_" + "أ" * 25,
            "#طقس_الأردن",
            "الأردن",
        ])
        self.assertEqual(kept, ["طقس_الأردن", "الأردن"])

        with self.assertRaises(GeminiPermanentError) as caught:
            validate_hashtags(["أربع_كلمات_في_وسم_واحد", "ا" * 31])
        self.assertEqual(caught.exception.error_code, "facebook_hashtags_invalid")

    def test_funny_radar_script_strips_tashkeel_in_validation_and_before_tts(self):
        topic = _make_topic()
        funny_validated = validate_trend_reel_script(
            _valid_trend_script_raw(tone="funny", with_tashkeel=True),
            topic,
        )
        self.assertIsNone(TASHKEEL_RE.search(funny_validated["narration"]))
        self.assertIsNone(TASHKEEL_RE.search(funny_validated["caption"]))
        for tag in funny_validated["hashtags"]:
            self.assertIsNone(TASHKEEL_RE.search(tag))
        for scene in funny_validated["scenes"]:
            self.assertIsNone(TASHKEEL_RE.search(scene["heading"]))
            self.assertIsNone(TASHKEEL_RE.search(scene["body"]))

        serious_validated = validate_trend_reel_script(
            _valid_trend_script_raw(tone="serious", with_tashkeel=True),
            topic,
        )
        self.assertIsNotNone(TASHKEEL_RE.search(serious_validated["narration"]))

        # Verify generate_reel_artifact also strips tashkeel before TTS for funny trend scripts
        captured_tts: list[str] = []

        class _Voice:
            def generate(self, narration: str, output_path: Path) -> str:
                captured_tts.append(narration)
                output_path.write_bytes(b"mp3-bytes" * 200)
                return str(output_path)

        class _Renderer:
            def render(self, *, workdir, scenes, clip_paths, voiceover_path, music_path, output_path):
                output_path.write_bytes(VALID_MP4_BYTES)
                return {
                    "duration_sec": 25.0,
                    "width": 1080,
                    "height": 1920,
                    "video_codec": "h264",
                    "audio_codec": "aac",
                    "size_bytes": output_path.stat().st_size,
                }

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            assets = []
            for idx in range(1, 6):
                clip = root / f"clip_{idx}.mp4"
                clip.write_bytes(b"mp4")
                assets.append(WikimediaVideoAsset(
                    candidate=WikimediaVideoCandidate(
                        title=f"File:clip_{idx}.mp4",
                        source_page_url=f"https://commons.wikimedia.org/wiki/File:clip_{idx}.mp4",
                        download_url=f"https://upload.wikimedia.org/wikipedia/commons/a/a1/clip_{idx}.mp4",
                        mime_type="video/mp4",
                        size_bytes=1000,
                        license_short_name="CC BY 4.0",
                        license_url="https://creativecommons.org/licenses/by/4.0/",
                        artist="Creator",
                        credit="Creator",
                        description="clip",
                    ),
                    local_path=str(clip),
                ))
            raw_funny_script = dict(funny_validated)
            raw_funny_script["narration"] = _valid_trend_script_raw(tone="funny", with_tashkeel=True)["narration"]
            generate_reel_artifact(
                workdir=root,
                script=raw_funny_script,
                video_assets=assets,
                voice_generator=_Voice(),
                renderer=_Renderer(),
            )
        self.assertEqual(len(captured_tts), 1)
        self.assertIsNone(TASHKEEL_RE.search(captured_tts[0]))

    def test_scene_fallback_queries_order_pools_and_deterministic_rotation(self):
        self.assertEqual(len(WEATHER_FALLBACK_QUERIES), 10)
        self.assertEqual(len(GENERAL_FALLBACK_QUERIES), 10)
        for local_query in ("Amman", "Amman street", "Jordan city", "Amman traffic", "Jordan landscape"):
            self.assertIn(local_query, GENERAL_FALLBACK_QUERIES)

        steps = _scene_fallback_queries(
            "old man walking street",
            topic_kind="trend_news",
            rotation_seed="job-abc:1",
            scene_index=1,
        )
        self.assertEqual(steps[0], ("original", "old man walking street"))
        self.assertEqual(steps[1], ("first_two_words", "old man"))
        self.assertEqual(steps[2], ("single_keyword", "walking"))
        self.assertEqual(steps[3], ("single_keyword", "street"))
        self.assertEqual(steps[4][0], "generic_query")

        # Deterministic rotation: same seed+index -> same order; different scene_index or job_id -> rotated
        steps_same = _scene_fallback_queries("xyz", topic_kind="trend_news", rotation_seed="job-abc:1", scene_index=1)
        steps_other_scene = _scene_fallback_queries("xyz", topic_kind="trend_news", rotation_seed="job-abc:1", scene_index=2)
        steps_other_job = _scene_fallback_queries("xyz", topic_kind="trend_news", rotation_seed="job-xyz:1", scene_index=1)
        self.assertEqual(steps_same, _scene_fallback_queries("xyz", topic_kind="trend_news", rotation_seed="job-abc:1", scene_index=1))
        generic_same = [q for kind, q in steps_same if kind == "generic_query"]
        generic_other_scene = [q for kind, q in steps_other_scene if kind == "generic_query"]
        generic_other_job = [q for kind, q in steps_other_job if kind == "generic_query"]
        self.assertEqual(set(generic_same), set(GENERAL_FALLBACK_QUERIES))
        self.assertTrue(generic_same != generic_other_scene or generic_same != generic_other_job)

    def test_download_wikimedia_passes_single_keyword_and_rotates_generic_queries(self):
        searched: list[str] = []

        class _Client:
            def search_videos(self, query: str, limit: int = 50):
                searched.append(query)
                return []

        def _fake_bg(dest, *, duration_seconds=8.0):
            path = Path(dest)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"bg")
            return str(path)

        scenes = [
            {"heading": "1", "body": "a", "search_query": "old man walking"},
            {"heading": "2", "body": "b", "search_query": "office desk"},
            {"heading": "3", "body": "c", "search_query": "rain street"},
            {"heading": "4", "body": "d", "search_query": "coffee shop"},
            {"heading": "5", "body": "e", "search_query": "city bus"},
        ]
        with tempfile.TemporaryDirectory() as td:
            download_wikimedia_only_scene_videos(
                scenes,
                td,
                _Client(),
                background_generator=_fake_bg,
                job_id="job-rotate-1",
                reel_index=1,
            )
        self.assertIn("walking", searched)
        self.assertIn("office", searched)
        self.assertIn("Amman", searched)

    def test_offline_script_bank_scenes_display_arabic_topic_and_stripped_narration_slices(self):
        self.assertGreaterEqual(len(OFFLINE_SCRIPT_BANK), 27)
        for item in OFFLINE_SCRIPT_BANK:
            topic = item["topic"]
            narration = item["narration"]
            scenes = item["scenes"]
            self.assertEqual(len(scenes), 5)
            self.assertGreaterEqual(tashkeel_ratio(narration), 0.55)
            reconstructed_words: list[str] = []
            for scene in scenes:
                self.assertEqual(scene["heading"], topic)
                body = scene["body"]
                self.assertTrue(body)
                self.assertIsNone(TASHKEEL_RE.search(body))
                words = body.split()
                self.assertLessEqual(len(words), 14)
                reconstructed_words.extend(words)
                # English search_query stays intact
                self.assertRegex(scene["search_query"], r"[A-Za-z]")
            self.assertEqual(reconstructed_words, strip_arabic_tashkeel(narration).split())


if __name__ == "__main__":
    unittest.main()
