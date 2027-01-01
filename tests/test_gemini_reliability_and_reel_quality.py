"""Offline tests for the Gemini reliability changes and the reel text/background quality rules.

No test here touches the network: Gemini, Wikimedia, the voice generator and the renderer are fakes.
"""

import json
import logging
import os
import re
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from workers.generators.facebook_news_generator import (
    FACEBOOK_MAX_OUTPUT_TOKENS,
    FACEBOOK_POST_STYLES,
    MAX_HASHTAG_CHARS,
    MAX_HASHTAG_WORDS,
    _validate_generated_posts,
    validate_hashtags,
)
from workers.generators.gemini_client import (
    DEFAULT_FALLBACK_MODELS,
    DEFAULT_PRIMARY_MODEL,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_INSTAGRAM_CALLS_PER_ATTEMPT,
    MAX_OUTPUT_TOKENS,
    MAX_REQUEST_ATTEMPTS,
    RETRY_BACKOFF_SECONDS,
    GeminiCallBudget,
    GeminiClient,
    GeminiPermanentError,
    GeminiTransientError,
)
from workers.generators.instagram_reels_generator import (
    BRAND_BACKGROUND_HEX,
    GENERAL_FALLBACK_QUERIES,
    INSTAGRAM_MAX_OUTPUT_TOKENS,
    WEATHER_FALLBACK_QUERIES,
    WIKIMEDIA_NETWORK_FAILURE_LIMIT,
    InstagramReelsGenerator,
    ReelArtifactError,
    WikimediaError,
    WikimediaVideoCandidate,
    _scene_fallback_queries,
    build_trend_reel_script_prompt,
    download_wikimedia_only_scene_videos,
    validate_trend_reel_script,
)
from workers.generators.offline_reel_scripts import (
    DISPLAY_BODY_MAX_WORDS,
    OFFLINE_SCRIPT_BANK,
    offline_display_scenes,
    split_narration_for_display,
    strip_arabic_diacritics,
)
from workers.runner import _safe_handler_summary
from workers.trends.radar import RadarTopic


OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 29, 17, 45, tzinfo=ZoneInfo("Asia/Amman"))
_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_LATIN_RE = re.compile(r"[A-Za-z]")


class _Response:
    def __init__(self, status_code=200, payload=None, text="SECRET_RESPONSE_BODY"):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _ok(result: dict, finish_reason: str = "STOP") -> _Response:
    return _Response(200, {
        "candidates": [{
            "finishReason": finish_reason,
            "content": {"parts": [{"text": json.dumps(result, ensure_ascii=False)}]},
        }]
    })


def _finished(finish_reason: str, text: str = '{"partial": tr') -> _Response:
    return _Response(200, {
        "candidates": [{
            "finishReason": finish_reason,
            "content": {"parts": [{"text": text}]},
        }]
    })


class _Session:
    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls: list[dict] = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})
        outcome = self._outcomes[min(len(self.calls) - 1, len(self._outcomes) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _BudgetRepo:
    def __init__(self, job_id="job-1", target="facebook_news_generate"):
        self.rows = [{
            "id": job_id,
            "owner_user_id": OWNER,
            "target_key": target,
            "status": "publishing",
            "attempts": 1,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }]

    def list_publish_jobs(self, owner_user_id, limit=100):
        return [dict(row) for row in self.rows][:limit]


def _client(outcomes, *, sleeps=None, model=None, fallback_models=None):
    session = _Session(outcomes)
    repo = _BudgetRepo()
    budget = GeminiCallBudget(repo, now=NOW)
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("GEMINI_MODEL", None)
        os.environ.pop("GEMINI_FALLBACK_MODELS", None)
        client = GeminiClient(
            api_key="super-secret-api-key-123",
            model=model,
            fallback_models=fallback_models,
            session=session,
            budget=budget,
            sleep=(sleeps.append if sleeps is not None else (lambda _s: None)),
        )
    return client, session, budget


_JOB = {"id": "job-1", "target_key": "facebook_news_generate", "attempts": 1}


def _generate(client, **kwargs):
    return client.generate_json(
        owner_user_id=OWNER,
        job=_JOB,
        prompt="hello",
        response_schema={"type": "OBJECT"},
        **kwargs,
    )


class GeminiModelOrderAndLimitsTests(unittest.TestCase):
    def test_defaults_put_the_lighter_model_first(self):
        self.assertEqual(DEFAULT_PRIMARY_MODEL, "gemini-3.5-flash-lite")
        self.assertEqual(DEFAULT_FALLBACK_MODELS, ("gemini-3.8-flash",))
        self.assertEqual(DEFAULT_TIMEOUT_SECONDS, 75.0)
        self.assertEqual(RETRY_BACKOFF_SECONDS, (10.0, 30.0))
        self.assertEqual(MAX_REQUEST_ATTEMPTS, 3)
        self.assertEqual(MAX_OUTPUT_TOKENS, 4096)
        self.assertEqual(FACEBOOK_MAX_OUTPUT_TOKENS, 3072)
        self.assertEqual(INSTAGRAM_MAX_OUTPUT_TOKENS, 3072)
        # One logical call must fit well inside the 20-minute workflow limit.
        worst_case = MAX_REQUEST_ATTEMPTS * DEFAULT_TIMEOUT_SECONDS + sum(RETRY_BACKOFF_SECONDS)
        self.assertLessEqual(worst_case, 270)

    def test_attempts_rotate_primary_fallback_primary(self):
        sleeps: list[float] = []
        client, session, _budget = _client(
            [_Response(503, {}), _Response(503, {}), _ok({"ok": True})],
            sleeps=sleeps,
        )
        self.assertEqual(_generate(client), {"ok": True})
        urls = [call["url"] for call in session.calls]
        self.assertEqual(len(urls), 3)
        self.assertIn("/models/gemini-3.5-flash-lite:generateContent", urls[0])
        self.assertIn("/models/gemini-3.8-flash:generateContent", urls[1])
        self.assertIn("/models/gemini-3.5-flash-lite:generateContent", urls[2])
        self.assertEqual(sleeps, [10.0, 30.0])
        self.assertEqual(session.calls[0]["kwargs"]["timeout"], 75.0)

    def test_single_model_is_reused_when_fallback_is_disabled(self):
        client, session, _budget = _client(
            [_Response(503, {}), _ok({"ok": True})],
            fallback_models="none",
        )
        self.assertEqual(_generate(client), {"ok": True})
        self.assertTrue(all("gemini-3.5-flash-lite" in call["url"] for call in session.calls))

    def test_requested_output_tokens_reach_the_request_body(self):
        client, session, _budget = _client([_ok({"ok": True})])
        _generate(client, max_output_tokens=FACEBOOK_MAX_OUTPUT_TOKENS)
        body = session.calls[0]["kwargs"]["json"]
        self.assertEqual(body["generationConfig"]["maxOutputTokens"], 3072)
        self.assertNotIn("thinkingConfig", body["generationConfig"])


class GeminiUnusableAnswerTests(unittest.TestCase):
    def test_truncated_answer_then_good_answer_is_one_budget_call(self):
        client, session, budget = _client([_finished("MAX_TOKENS"), _ok({"posts": ["ok"]})])
        with mock.patch.object(budget, "reserve_call", wraps=budget.reserve_call) as reserve_spy:
            with self.assertLogs("workers.generators.gemini_client", level=logging.WARNING) as logs:
                result = _generate(client)
        self.assertEqual(result, {"posts": ["ok"]})
        self.assertEqual(reserve_spy.call_count, 1)
        self.assertEqual(len(session.calls), 2)
        self.assertIn("gemini-3.5-flash-lite", session.calls[0]["url"])
        self.assertIn("gemini-3.8-flash", session.calls[1]["url"])
        joined = "\n".join(logs.output)
        self.assertIn("MAX_TOKENS", joined)
        self.assertIn("gemini-3.5-flash-lite", joined)
        self.assertIn("attempt 1/3", joined)
        self.assertNotIn("super-secret-api-key-123", joined)
        self.assertNotIn("SECRET_RESPONSE_BODY", joined)
        self.assertNotIn("partial", joined)

    def test_three_truncated_answers_fail_with_output_truncated(self):
        client, session, _budget = _client([_finished("MAX_TOKENS")])
        with self.assertRaises(GeminiPermanentError) as caught:
            _generate(client)
        self.assertEqual(caught.exception.error_code, "gemini_output_truncated")
        self.assertEqual(len(session.calls), 3)

    def test_safety_and_recitation_are_not_retried(self):
        for finish_reason, expected in (
            ("SAFETY", "gemini_safety_finish"),
            ("RECITATION", "gemini_recitation_finish"),
        ):
            with self.subTest(finish_reason=finish_reason):
                client, session, _budget = _client([_finished(finish_reason), _ok({"ok": True})])
                with self.assertRaises(GeminiPermanentError) as caught:
                    _generate(client)
                self.assertEqual(caught.exception.error_code, expected)
                self.assertEqual(len(session.calls), 1)

    def test_invalid_json_then_good_answer_succeeds(self):
        client, session, _budget = _client([_finished("STOP", text="not json at all"), _ok({"ok": 1})])
        self.assertEqual(_generate(client), {"ok": 1})
        self.assertEqual(len(session.calls), 2)

    def test_empty_candidates_three_times_fail_with_empty_response(self):
        client, session, _budget = _client([_Response(200, {"candidates": []})])
        with self.assertRaises(GeminiPermanentError) as caught:
            _generate(client)
        self.assertEqual(caught.exception.error_code, "gemini_empty_response")
        self.assertEqual(len(session.calls), 3)

    def test_old_generic_incomplete_code_is_gone(self):
        repo_root = Path(__file__).resolve().parents[1]
        source = (repo_root / "workers" / "generators" / "gemini_client.py").read_text(encoding="utf-8")
        self.assertNotIn("gemini_response_incomplete", source)

    def test_service_errors_stay_retryable_for_the_job(self):
        client, session, _budget = _client([_Response(503, {})])
        with self.assertRaises(GeminiTransientError) as caught:
            _generate(client)
        self.assertEqual(caught.exception.error_code, "gemini_http_5xx")
        self.assertEqual(len(session.calls), 3)


class HashtagRuleTests(unittest.TestCase):
    def test_headline_length_hashtag_is_dropped_without_failing(self):
        headline = "البرلمان_الأردني_يقر_رفع_السن_القانونية_للتقاعد_عامين"
        cleaned = validate_hashtags([headline, "الأردن", "راتب_التقاعد", "قانون_الضمان", "عمان"])
        self.assertEqual(cleaned, ["الأردن", "راتب_التقاعد", "قانون_الضمان", "عمان"])
        self.assertEqual((MAX_HASHTAG_WORDS, MAX_HASHTAG_CHARS), (3, 30))

    def test_three_word_hashtag_is_kept_and_four_words_dropped(self):
        cleaned = validate_hashtags(["حالة_الطقس_اليوم", "حالة_الطقس_في_الأردن", "شتاء"])
        self.assertEqual(cleaned, ["حالة_الطقس_اليوم", "شتاء"])

    def test_only_overlong_hashtags_is_an_error(self):
        with self.assertRaises(ReelArtifactError) as caught:
            validate_hashtags(
                ["كلمة_ثانية_ثالثة_رابعة_خامسة"],
                error_cls=ReelArtifactError,
                error_prefix="trend_script",
            )
        self.assertEqual(caught.exception.error_code, "trend_script_hashtags_invalid")

    def test_prompts_no_longer_ask_for_the_trend_phrase_as_a_hashtag(self):
        prompt = build_trend_reel_script_prompt(_topic())
        self.assertNotIn("أولها عبارة الترند نفسها", prompt)
        self.assertIn("ولا تستعمل عنوان الخبر كاملاً وسماً", prompt)
        self.assertIn("العربية الفصحى", prompt)
        self.assertIn("اللهجة المصرية", prompt)
        self.assertIn("old man walking", prompt)


def _topic(topic_id="retire0000000001") -> RadarTopic:
    return RadarTopic(
        topic_id=topic_id,
        query="راتب التقاعد",
        score=5000,
        approx_traffic=200,
        kind="news",
        evidence=({
            "title": "نقاش حول سن التقاعد",
            "snippet": "جدل واسع حول تعديل سن التقاعد وأثره على الموظفين.",
            "url": "https://example.jo/news/retirement",
            "source": "وكالة محلية",
        },),
        sensitive=False,
    )


def _trend_payload(tone: str) -> dict:
    question = "قَدِّيش ضايلكم للتقاعد؟"
    narration = (
        "يعني الواحد منّا يدوب مَسِك ورقة التَّقاعد وحكى خلص ارتحنا من الدوام والصحوة بكير، "
        "طلعله خبر جديد عن سن التقاعد وقلب الحسبة كلها من أول وجديد عليه وعلى زملاءه. "
        "صرنا نعد الأيام والشهور على الأصابع، وكل ما قربنا من خط النهاية بنلاقيه بعد عنا شوي. "
        "المهم نضل نضحك ونكمل شغلنا لحد ما تيجي الورقة الأخيرة. "
        f"{question}"
    )
    return {
        "topic": "راتب التَّقاعد",
        "tone": tone,
        "hook": "خبر التَّقاعد قلب الحسبة",
        "narration": narration,
        "closing_question": question,
        "caption": f"سن التقاعد حديث الناس اليوم.\n\n{question}\n\nالمصدر: وكالة محلية",
        "hashtags": [
            "البرلمان_الأردني_يقر_رفع_السن_القانونية_للتقاعد_عامين",
            "الأردن",
            "راتب_التَّقاعد",
        ],
        "scenes": [
            {"heading": "خبر التَّقاعد قلب الحسبة", "body": "ورقة التَّقاعد صارت أبعد شوي.", "search_query": "old man walking"},
            {"heading": "نعد الأيام", "body": "الحسبة كلها تغيرت علينا.", "search_query": "calendar desk"},
            {"heading": "الدوام مكمل", "body": "الصحوة بكير لسا معنا.", "search_query": "office desk"},
            {"heading": "خط النهاية", "body": "كل ما قربنا بعد عنا.", "search_query": "city street"},
            {"heading": "نضل نضحك", "body": "لحد ما تيجي الورقة الأخيرة.", "search_query": "people walking"},
        ],
    }


class DiacriticsRuleTests(unittest.TestCase):
    def test_funny_trend_script_is_returned_without_diacritics(self):
        script = validate_trend_reel_script(_trend_payload("funny"), _topic())
        fields = [script["topic"], script["hook"], script["narration"], script["closing_question"], script["caption"]]
        fields += script["hashtags"]
        for scene in script["scenes"]:
            fields += [scene["heading"], scene["body"]]
        for value in fields:
            self.assertIsNone(_DIACRITICS_RE.search(value), value)
        self.assertEqual(script["hashtags"], ["الأردن", "راتب_التقاعد"])
        self.assertEqual(script["scenes"][0]["heading"], script["hook"])
        self.assertTrue(script["caption"].endswith("المصدر: وكالة محلية"))
        self.assertEqual(script["scenes"][0]["search_query"], "old man walking")

    def test_serious_trend_script_keeps_its_diacritics(self):
        script = validate_trend_reel_script(_trend_payload("serious"), _topic())
        self.assertIsNotNone(_DIACRITICS_RE.search(script["narration"]))
        self.assertIsNotNone(_DIACRITICS_RE.search(script["hook"]))

    def test_strip_keeps_letters_and_punctuation(self):
        self.assertEqual(strip_arabic_diacritics("مَسِك عصا التَّقاعد، عُمـر!"), "مسك عصا التقاعد، عمر!")

    def test_funny_facebook_post_is_returned_without_diacritics(self):
        url = "https://example.jo/news/retirement"
        question = "شو رأيكم يا جماعة؟"
        message = (
            "اليوم الكل بيحكي عن سن التَّقاعد، والواحد منّا صار يعد الأيام عَ الأصابع "
            "ويحسب قديش ضايله لحد ما يرتاح من الصحوة بكير والدوام. " + question
        )
        output = {"posts": [{
            "title": "حديث التَّقاعد اليوم",
            "hook": "سن التَّقاعد حديث الناس",
            "message": message,
            "closing_question": question,
            "tone": "funny",
            "style": FACEBOOK_POST_STYLES[0],
            "hashtags": ["راتب_التَّقاعد", "الأردن"],
            "source_url": url,
        }]}
        posts = _validate_generated_posts(
            output, allowed_urls={url}, require_saraya_domain=False, expected_count=1,
        )
        post = posts[0]
        for value in (post["title"], post["hook"], post["message"], post["closing_question"], *post["hashtags"]):
            self.assertIsNone(_DIACRITICS_RE.search(value), value)
        self.assertEqual(post["hashtags"], ["راتب_التقاعد", "الأردن"])


def _candidate(tag: str) -> WikimediaVideoCandidate:
    return WikimediaVideoCandidate(
        title=f"File:{tag}.webm",
        source_page_url=f"https://commons.wikimedia.org/wiki/File:{tag}.webm",
        download_url=f"https://upload.wikimedia.org/wikipedia/commons/a/ab/{tag}.webm",
        mime_type="video/webm",
        size_bytes=256000,
        license_short_name="CC BY 4.0",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        artist="Contributor",
        credit="Own work",
        description=f"Clip {tag}",
    )


def _fake_background(destination, *, duration_seconds=8.0, width=1080, height=1920):
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"fake-gradient-mp4" * 200)
    return str(target)


class SceneSearchChainTests(unittest.TestCase):
    def test_chain_adds_single_keywords_longest_first_then_whole_generic_pool(self):
        steps = _scene_fallback_queries("elderly man counting money")
        kinds = [kind for kind, _query in steps]
        self.assertEqual(steps[0], ("original", "elderly man counting money"))
        self.assertEqual(steps[1], ("first_two_words", "elderly man"))
        self.assertEqual(steps[2], ("single_keyword", "counting"))
        self.assertEqual(steps[3], ("single_keyword", "elderly"))
        self.assertEqual(kinds.count("single_keyword"), 2)
        generic = [query for kind, query in steps if kind == "generic_query"]
        self.assertEqual(sorted(generic), sorted(GENERAL_FALLBACK_QUERIES))

    def test_generic_pools_have_ten_entries_and_local_footage(self):
        self.assertEqual(len(GENERAL_FALLBACK_QUERIES), 10)
        self.assertEqual(len(WEATHER_FALLBACK_QUERIES), 10)
        for local in ("Amman", "Amman street", "Jordan city", "Amman traffic", "Jordan landscape"):
            self.assertIn(local, GENERAL_FALLBACK_QUERIES)

    def test_rotation_seed_changes_where_the_generic_pool_starts(self):
        first = [q for kind, q in _scene_fallback_queries("x", rotation_seed=0) if kind == "generic_query"]
        fourth = [q for kind, q in _scene_fallback_queries("x", rotation_seed=3) if kind == "generic_query"]
        self.assertEqual(first[0], GENERAL_FALLBACK_QUERIES[0])
        self.assertEqual(fourth[0], GENERAL_FALLBACK_QUERIES[3])
        self.assertEqual(sorted(first), sorted(fourth))
        weather = [
            q for kind, q in _scene_fallback_queries("x", topic_kind="trend_weather", rotation_seed=12)
            if kind == "generic_query"
        ]
        self.assertEqual(weather[0], WEATHER_FALLBACK_QUERIES[2])

    def test_single_keyword_match_is_recorded_on_the_asset(self):
        searched: list[str] = []

        class Client:
            def search_videos(self, query, limit=10):
                searched.append(query)
                return [_candidate(f"clip-{len(searched)}")] if query == "calendar" else []

            def download_video(self, candidate, destination):
                Path(destination).parent.mkdir(parents=True, exist_ok=True)
                Path(destination).write_bytes(b"fake-webm")
                return str(destination)

        scenes = [{"heading": "أ", "body": "ب", "search_query": "wall calendar pages turning"}] * 5
        with tempfile.TemporaryDirectory() as tmpdir:
            assets = download_wikimedia_only_scene_videos(
                scenes, tmpdir, Client(), background_generator=_fake_background,
            )
        self.assertTrue(all(asset.fallback_type == "single_keyword" for asset in assets))
        self.assertTrue(all(asset.matched_query == "calendar" for asset in assets))

    def test_network_outage_stops_searching_after_three_failures(self):
        searched: list[str] = []

        class DownClient:
            def search_videos(self, query, limit=10):
                searched.append(query)
                raise WikimediaError("wikimedia_search_network_error", retryable=True)

            def download_video(self, candidate, destination):  # pragma: no cover - never reached
                raise AssertionError("no download expected")

        scenes = [{"heading": "أ", "body": "ب", "search_query": f"scene query number {i}"} for i in range(5)]
        with tempfile.TemporaryDirectory() as tmpdir:
            assets = download_wikimedia_only_scene_videos(
                scenes, tmpdir, DownClient(), background_generator=_fake_background,
            )
        self.assertEqual(WIKIMEDIA_NETWORK_FAILURE_LIMIT, 3)
        self.assertEqual(len(searched), 3)
        self.assertEqual(len(assets), 5)
        self.assertTrue(all(asset.fallback_type == "ffmpeg_gradient" for asset in assets))
        self.assertEqual(assets[0].wikimedia_error_code, "wikimedia_search_network_error")
        self.assertEqual(assets[4].wikimedia_error_code, "wikimedia_search_skipped_after_network_failures")
        self.assertEqual(assets[0].matched_query, f"color:{BRAND_BACKGROUND_HEX}")


class OfflineBankDisplayTextTests(unittest.TestCase):
    def test_every_offline_script_gets_arabic_on_screen_text(self):
        for script in OFFLINE_SCRIPT_BANK:
            with self.subTest(script_id=script["script_id"]):
                display = offline_display_scenes(script)
                self.assertEqual(len(display), 5)
                for original, shown in zip(script["scenes"], display):
                    self.assertEqual(shown["search_query"], original["search_query"])
                    self.assertEqual(shown["heading"], strip_arabic_diacritics(script["topic"]))
                    self.assertTrue(shown["body"].strip())
                    self.assertIsNone(_LATIN_RE.search(shown["heading"]), shown["heading"])
                    self.assertIsNone(_LATIN_RE.search(shown["body"]), shown["body"])
                    self.assertIsNone(_DIACRITICS_RE.search(shown["body"]), shown["body"])
                    self.assertLessEqual(len(shown["body"].split()), DISPLAY_BODY_MAX_WORDS)

    def test_segments_follow_the_narration_in_order(self):
        narration = " ".join(f"كلمة{i}" for i in range(1, 24))
        segments = split_narration_for_display(narration, parts=5)
        self.assertEqual(len(segments), 5)
        self.assertEqual(" ".join(segments).split(), narration.split())
        long_narration = " ".join(f"ك{i}" for i in range(1, 101))
        self.assertTrue(all(len(part.split()) <= DISPLAY_BODY_MAX_WORDS for part in split_narration_for_display(long_narration)))


class _Repo:
    def __init__(self, job_id):
        self.rows = [{
            "id": job_id,
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_generate",
            "status": "publishing",
            "attempts": 1,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }]
        self.drafts: list[dict] = []

    def list_publish_jobs(self, owner_user_id, limit=500):
        return [dict(row) for row in self.rows][:limit]

    def list_drafts(self, owner_user_id):
        return [dict(row) for row in self.drafts]

    def list_content_history(self, owner_user_id, limit=500):
        return []

    def save_draft(self, owner_user_id, draft):
        self.drafts.append(dict(draft))
        return dict(draft)

    def upload_media_asset(self, owner_user_id, local_path, *, original_filename="generated-reel.mp4", duration_sec, width, height):
        asset_id = str(uuid.uuid4())
        return {"id": asset_id, "asset_id": asset_id, "storage_path": f"{owner_user_id}/{asset_id}.mp4"}

    def delete_media_asset(self, owner_user_id, asset_id, *, storage_path=None):
        return None


class _Radar:
    def __init__(self, topics):
        self._topics = list(topics)

    def fetch_topics(self):
        return list(self._topics)


class _FailingGemini:
    def __init__(self, codes):
        self._codes = list(codes)
        self.calls: list[dict] = []

    def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        code = self._codes[min(len(self.calls) - 1, len(self._codes) - 1)]
        raise GeminiTransientError(code)


class _Voice:
    def __init__(self):
        self.narrations: list[str] = []

    def generate(self, narration, output_path):
        self.narrations.append(narration)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"fake-audio" * 50)
        return str(output_path)


class _Renderer:
    def __init__(self):
        self.scenes_seen: list[list[dict]] = []

    def render(self, *, workdir, scenes, clip_paths, voiceover_path, music_path, output_path):
        self.scenes_seen.append([dict(scene) for scene in scenes])
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 160_000)
        return {
            "duration_sec": 21.0,
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
            "audio_codec": "aac",
            "size_bytes": Path(output_path).stat().st_size,
        }


class _EmptyWikimedia:
    def search_videos(self, query, limit=10):
        return []

    def download_video(self, candidate, destination):  # pragma: no cover - never reached
        raise AssertionError("no download expected")


def _instagram_job(job_id):
    return {
        "job_id": job_id,
        "owner_user_id": OWNER,
        "platform": "instagram",
        "target_key": "instagram_reels_generate",
        "payload": {},
        "execution_mode": "dry_run",
        "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
        "_schedule_rows": [{
            "id": "sched-ig",
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_publish",
            "enabled": True,
            "execution_mode": "live",
            "require_approval": True,
            "timezone": "Asia/Amman",
            "schedule_slots": [
                {"local_time": "09:00", "weekdays": list(range(7))},
                {"local_time": "17:00", "weekdays": list(range(7))},
                {"local_time": "21:00", "weekdays": list(range(7))},
            ],
        }],
    }


class TrendLoopAndSummaryTests(unittest.TestCase):
    def test_loop_stops_at_the_call_limit_and_reports_errors_in_order(self):
        job_id = "ig-task14-001"
        # Six eligible topics, each with its own query so none counts as already used.
        evidence = _topic().evidence
        topics = [
            RadarTopic(
                topic_id=f"t{i:015d}",
                query=f"موضوع رقم {i}",
                score=1000 - i,
                approx_traffic=100,
                kind="news",
                evidence=evidence,
                sensitive=False,
            )
            for i in range(6)
        ]
        gemini = _FailingGemini(["gemini_http_5xx", "gemini_output_truncated", "gemini_http_5xx"])
        renderer = _Renderer()
        voice = _Voice()
        with tempfile.TemporaryDirectory() as tmpdir, mock.patch(
            "workers.generators.instagram_reels_generator.generate_brand_gradient_background",
            side_effect=_fake_background,
        ):
            generator = InstagramReelsGenerator(
                repository=_Repo(job_id),
                wikimedia_client=_EmptyWikimedia(),
                voice_generator=voice,
                renderer=renderer,
                workdir_root=tmpdir,
                gemini_client=gemini,
                trend_radar=_Radar(topics),
            )
            result = generator.handle(OWNER, _instagram_job(job_id))

        self.assertEqual(len(gemini.calls), MAX_INSTAGRAM_CALLS_PER_ATTEMPT)
        self.assertTrue(all(call["max_output_tokens"] == INSTAGRAM_MAX_OUTPUT_TOKENS for call in gemini.calls))
        self.assertEqual(result["trend_script_count"], 0)
        self.assertEqual(result["trend_error_code"], "gemini_http_5xx")
        self.assertEqual(result["trend_error_codes"], ["gemini_http_5xx", "gemini_output_truncated"])
        self.assertNotIn("gemini_duplicate_call_for_attempt", result["trend_error_codes"])
        self.assertEqual(result["generated_count"], 3)

        # All three reels came from the offline bank: their cards must be Arabic, never English.
        self.assertEqual(len(renderer.scenes_seen), 3)
        for scenes in renderer.scenes_seen:
            self.assertEqual(len(scenes), 5)
            for scene in scenes:
                self.assertIsNone(_LATIN_RE.search(scene["heading"]), scene["heading"])
                self.assertIsNone(_LATIN_RE.search(scene["body"]), scene["body"])
                self.assertTrue(scene["body"].strip())

        summary = _safe_handler_summary(result)
        self.assertEqual(summary["trend_error_code"], "gemini_http_5xx")
        self.assertEqual(summary["trend_error_codes"], ["gemini_http_5xx", "gemini_output_truncated"])
        self.assertEqual(summary["trend_script_count"], 0)

    def test_summary_filters_unsafe_trend_codes(self):
        summary = _safe_handler_summary({
            "status": "dry_run_completed",
            "trend_error_codes": ["ok_code", "bad code with spaces", 7, "ok_code", "second.code:1"],
            "trend_script_count": 2,
        })
        self.assertEqual(summary["trend_error_codes"], ["ok_code", "second.code:1"])
        self.assertEqual(summary["trend_script_count"], 2)


class ArabicCaptionCardLayoutTests(unittest.TestCase):
    """The caption text is reshaped and reordered in Python, so Pillow must not lay it out again.

    With libraqm available, Pillow's own bidi pass reversed the already-reordered line and the
    Arabic on the card came out mirrored. BASIC layout draws the prepared string as given.
    """

    def _renderer_or_skip(self):
        from workers.generators.instagram_reels_generator import FFmpegReelRenderer

        renderer = FFmpegReelRenderer()
        font_path = getattr(renderer, "_font_path", "")
        if not font_path or not Path(font_path).is_file():
            self.skipTest("no caption font installed on this machine")
        return renderer, font_path

    def test_overlay_loads_fonts_with_basic_layout(self):
        from PIL import ImageFont

        renderer, _font_path = self._renderer_or_skip()
        real_truetype = ImageFont.truetype
        seen_engines: list[object] = []

        def spy(*args, **kwargs):
            seen_engines.append(kwargs.get("layout_engine"))
            return real_truetype(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(ImageFont, "truetype", side_effect=spy):
            renderer._overlay(
                {"heading": "خبر التقاعد قلب الحسبة", "body": "صرنا نعد الأيام والشهور على الأصابع."},
                Path(tmpdir) / "card.png",
            )
        self.assertEqual(len(seen_engines), 2)
        self.assertTrue(all(engine == ImageFont.Layout.BASIC for engine in seen_engines), seen_engines)

    def test_prepared_text_with_basic_layout_matches_native_arabic_layout(self):
        from PIL import Image, ImageDraw, ImageFont, features

        from workers.generators.instagram_reels_generator import shape_arabic_overlay_text

        _renderer, font_path = self._renderer_or_skip()
        if not features.check("raqm"):
            self.skipTest("libraqm is not available, so there is no native layout to compare with")

        text = "النسخ الاحتياطي وحماية الملفات"

        def ink_columns(value: str, engine) -> list[int]:
            font = ImageFont.truetype(font_path, 48, layout_engine=engine)
            image = Image.new("L", (1000, 120), 0)
            ImageDraw.Draw(image).text((20, 20), value, font=font, fill=255)
            box = image.getbbox()
            self.assertIsNotNone(box)
            cropped = image.crop(box).point(lambda px: 255 if px > 96 else 0)
            width, height = cropped.size
            pixels = cropped.load()
            return [sum(1 for y in range(height) if pixels[x, y]) for x in range(width)]

        native = ink_columns(text, ImageFont.Layout.RAQM)
        prepared_basic = ink_columns(shape_arabic_overlay_text(text), ImageFont.Layout.BASIC)
        prepared_raqm = ink_columns(shape_arabic_overlay_text(text), ImageFont.Layout.RAQM)

        def distance(a: list[int], b: list[int]) -> float:
            length = min(len(a), len(b))
            diff = sum(abs(a[i] - b[i]) for i in range(length)) + abs(len(a) - len(b)) * 10
            return diff / max(1, sum(a))

        # Same word order and letter forms as the native Arabic layout...
        self.assertLess(distance(native, prepared_basic), 0.25)
        # ...while the old double layout (prepared text laid out again) is visibly different.
        self.assertGreater(distance(native, prepared_raqm), 0.5)


if __name__ == "__main__":
    unittest.main()
