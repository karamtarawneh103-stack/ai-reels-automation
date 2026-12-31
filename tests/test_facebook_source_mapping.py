"""Offline tests: Facebook posts name their source by number and valid posts are kept."""

import json
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from workers.generators.facebook_news_generator import (
    FACEBOOK_POST_STYLES,
    FacebookNewsGenerator,
    _validate_generated_posts,
    build_facebook_post_schema,
    build_facebook_trend_prompt,
    validate_generated_posts_keeping_valid,
)
from workers.generators.gemini_client import GeminiPermanentError
from workers.runner import _safe_handler_summary
from workers.trends.radar import RadarTopic


OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 29, 19, 8, tzinfo=ZoneInfo("Asia/Amman"))
URL_A1 = "https://news.example.jo/weather/cold-front?id=1&utm=x"
URL_A2 = "https://other.example.jo/weather/second"
URL_B1 = "https://news.example.jo/pension/dates"


def _topics() -> list[RadarTopic]:
    return [
        RadarTopic(
            topic_id="a000000000000001",
            query="كتلة هوائية",
            score=9000,
            approx_traffic=10000,
            kind="weather",
            evidence=(
                {"title": "كتلة هوائية باردة", "snippet": "انخفاض على الحرارة وأمطار.", "url": URL_A1, "source": "طقس محلي"},
                {"title": "تفاصيل المنخفض", "snippet": "أمطار في معظم المناطق.", "url": URL_A2, "source": "قناة محلية"},
            ),
            sensitive=False,
        ),
        RadarTopic(
            topic_id="b000000000000002",
            query="راتب التقاعد",
            score=5000,
            approx_traffic=200,
            kind="news",
            evidence=(
                {"title": "موعد صرف الرواتب", "snippet": "الصرف في موعده المعتاد.", "url": URL_B1, "source": "وكالة محلية"},
            ),
            sensitive=False,
        ),
    ]


def _post(index, *, style=0, **overrides) -> dict:
    question = "شو رأيكم يا جماعة؟"
    post = {
        "title": f"عنوان المنشور رقم {index}",
        "hook": "حديث الناس اليوم",
        "message": (
            "اليوم الكل بيحكي عن هالموضوع والواحد منا صار يتابع الأخبار أول بأول "
            "ويحسب حسابه منذ الآن حتى الغد لكي لا يتفاجأ. " + question
        ),
        "closing_question": question,
        "tone": "funny",
        "style": FACEBOOK_POST_STYLES[style],
        "hashtags": ["الأردن", f"موضوع_{index}"],
        "source_index": index,
    }
    post.update(overrides)
    return post


_GROUPS = [[URL_A1, URL_A2], [URL_B1]]
_ALLOWED = {URL_A1, URL_A2, URL_B1}


class SourceIndexTests(unittest.TestCase):
    def test_schema_requires_source_index_and_not_source_url(self):
        item = build_facebook_post_schema(2)["properties"]["posts"]["items"]
        self.assertIn("source_index", item["required"])
        self.assertNotIn("source_url", item["required"])
        self.assertEqual(item["properties"]["source_index"], {"type": "INTEGER"})

    def test_trend_prompt_numbers_topics_and_shows_no_links(self):
        prompt = build_facebook_trend_prompt(_topics())
        payload = json.loads(prompt.split("TREND_TOPICS=", 1)[1])
        self.assertEqual([entry["index"] for entry in payload], [1, 2])
        self.assertNotIn("https://", prompt)
        self.assertIn("source_index", prompt)
        self.assertIn("لا تكتب أي رابط", prompt)

    def test_link_comes_from_our_data_for_the_named_topic(self):
        output = {"posts": [_post(2, style=0), _post(1, style=1)]}
        posts = _validate_generated_posts(
            output,
            allowed_urls=_ALLOWED,
            require_saraya_domain=False,
            expected_count=2,
            source_urls_by_index=_GROUPS,
        )
        self.assertEqual([post["source_url"] for post in posts], [URL_B1, URL_A1])

    def test_rewritten_model_url_is_ignored_when_the_index_is_valid(self):
        output = {"posts": [_post(1, source_url="https://news.example.jo/weather/cold-front")]}
        posts, errors = validate_generated_posts_keeping_valid(
            output,
            allowed_urls=_ALLOWED,
            require_saraya_domain=False,
            max_count=1,
            source_urls_by_index=_GROUPS,
        )
        self.assertEqual(posts[0]["source_url"], URL_A1)
        self.assertEqual(errors, [])

    def test_same_index_twice_uses_the_next_link_of_that_topic_then_fails(self):
        output = {"posts": [_post(1, style=0), _post(1, style=1), _post(1, style=2)]}
        posts, errors = validate_generated_posts_keeping_valid(
            output,
            allowed_urls=_ALLOWED,
            require_saraya_domain=False,
            max_count=3,
            source_urls_by_index=_GROUPS,
        )
        self.assertEqual([post["source_url"] for post in posts], [URL_A1, URL_A2])
        self.assertEqual(errors, ["facebook_source_url_invalid"])

    def test_missing_index_falls_back_to_an_exact_known_url_only(self):
        good = _post(1)
        good.pop("source_index")
        good["source_url"] = URL_B1
        bad = _post(2, style=1)
        bad["source_index"] = 9
        bad["source_url"] = "https://evil.example/news"
        posts, errors = validate_generated_posts_keeping_valid(
            {"posts": [good, bad]},
            allowed_urls=_ALLOWED,
            require_saraya_domain=False,
            max_count=2,
            source_urls_by_index=_GROUPS,
        )
        self.assertEqual([post["source_url"] for post in posts], [URL_B1])
        self.assertEqual(errors, ["facebook_source_url_invalid"])

    def test_boolean_is_not_accepted_as_an_index(self):
        post = _post(1)
        post["source_index"] = True
        with self.assertRaises(GeminiPermanentError) as caught:
            validate_generated_posts_keeping_valid(
                {"posts": [post]},
                allowed_urls=_ALLOWED,
                require_saraya_domain=False,
                max_count=1,
                source_urls_by_index=_GROUPS,
            )
        self.assertEqual(caught.exception.error_code, "facebook_source_url_invalid")


class KeepValidPostsTests(unittest.TestCase):
    def test_one_weak_post_does_not_discard_the_others(self):
        weak = _post(2, style=1, message="قصير؟")
        posts, errors = validate_generated_posts_keeping_valid(
            {"posts": [_post(1), weak]},
            allowed_urls=_ALLOWED,
            require_saraya_domain=False,
            max_count=2,
            source_urls_by_index=_GROUPS,
        )
        self.assertEqual(len(posts), 1)
        self.assertEqual(errors, ["facebook_output_length_invalid"])

    def test_no_usable_post_raises_the_first_reason(self):
        with self.assertRaises(GeminiPermanentError) as caught:
            validate_generated_posts_keeping_valid(
                {"posts": [_post(1, tone="sarcastic"), _post(2, style=1, message="قصير؟")]},
                allowed_urls=_ALLOWED,
                require_saraya_domain=False,
                max_count=2,
                source_urls_by_index=_GROUPS,
            )
        self.assertEqual(caught.exception.error_code, "facebook_tone_invalid")

    def test_empty_answer_is_refused(self):
        with self.assertRaises(GeminiPermanentError) as caught:
            validate_generated_posts_keeping_valid({"posts": []}, allowed_urls=_ALLOWED, require_saraya_domain=False)
        self.assertEqual(caught.exception.error_code, "facebook_output_count_invalid")

    def test_extra_posts_beyond_the_request_are_ignored(self):
        posts, _errors = validate_generated_posts_keeping_valid(
            {"posts": [_post(1), _post(2, style=1)]},
            allowed_urls=_ALLOWED,
            require_saraya_domain=False,
            max_count=1,
            source_urls_by_index=_GROUPS,
        )
        self.assertEqual(len(posts), 1)

    def test_strict_validator_still_refuses_a_repeated_style(self):
        with self.assertRaises(GeminiPermanentError) as caught:
            _validate_generated_posts(
                {"posts": [_post(1, style=0), _post(2, style=0)]},
                allowed_urls=_ALLOWED,
                require_saraya_domain=False,
                expected_count=2,
                source_urls_by_index=_GROUPS,
            )
        self.assertEqual(caught.exception.error_code, "facebook_style_duplicate")


class _Repo:
    def __init__(self):
        self.drafts: list[dict] = []

    def list_drafts(self, owner_user_id):
        return [dict(row) for row in self.drafts]

    def list_content_history(self, owner_user_id, limit=500):
        return []

    def save_draft(self, owner_user_id, draft):
        self.drafts.append(dict(draft))
        return dict(draft)


class _Gemini:
    def __init__(self, output):
        self.output = output
        self.calls: list[dict] = []

    def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        return self.output


class _Radar:
    def fetch_topics(self):
        return _topics()


class _NoSource:
    def fetch_recent_articles(self, limit=12):  # pragma: no cover - never reached
        raise AssertionError("the news source must not be used when the radar has topics")


def _job(job_id):
    return {
        "id": job_id,
        "owner_user_id": OWNER,
        "target_key": "facebook_news_generate",
        "attempts": 1,
        "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
        "_schedule_rows": [{
            "id": "sched-fb",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_publish",
            "enabled": True,
            "execution_mode": "live",
            "require_approval": True,
            "timezone": "Asia/Amman",
            "schedule_slots": [
                {"local_time": "09:00", "weekdays": list(range(7))},
                {"local_time": "21:00", "weekdays": list(range(7))},
            ],
        }],
    }


class HandlerTests(unittest.TestCase):
    def _run(self, output, job_id):
        repo = _Repo()
        gemini = _Gemini(output)
        generator = FacebookNewsGenerator(
            repository=repo,
            gemini_client=gemini,
            source_fetcher=_NoSource(),
            trend_radar=_Radar(),
        )
        return generator.handle(OWNER, _job(job_id)), repo, gemini

    def test_handler_saves_drafts_with_links_from_our_data(self):
        output = {"posts": [
            _post(1, source_url="https://made-up.example/link"),
            _post(2, style=1),
        ]}
        result, repo, gemini = self._run(output, "fb-task15-001")
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(result["requested_count"], 2)
        self.assertNotIn("post_error_codes", result)
        links = [draft["payload"]["variants"]["facebook"]["link_url"] for draft in repo.drafts]
        self.assertEqual(links, [URL_A1, URL_B1])
        self.assertNotIn("made-up.example", repr(repo.drafts))
        self.assertNotIn("https://", gemini.calls[0]["prompt"])

    def test_handler_keeps_the_valid_post_and_reports_the_dropped_one(self):
        output = {"posts": [_post(1), _post(7, style=1)]}
        result, repo, _gemini = self._run(output, "fb-task15-002")
        self.assertEqual(result["generated_count"], 1)
        self.assertEqual(result["post_error_codes"], ["facebook_source_url_invalid"])
        self.assertEqual(len(repo.drafts), 1)
        summary = _safe_handler_summary(result)
        self.assertEqual(summary["post_error_codes"], ["facebook_source_url_invalid"])
        self.assertEqual(summary["requested_count"], 2)
        self.assertEqual(summary["generated_count"], 1)

    def test_handler_fails_when_no_post_is_usable(self):
        output = {"posts": [_post(8), _post(9, style=1)]}
        repo = _Repo()
        generator = FacebookNewsGenerator(
            repository=repo,
            gemini_client=_Gemini(output),
            source_fetcher=_NoSource(),
            trend_radar=_Radar(),
        )
        with self.assertRaises(GeminiPermanentError) as caught:
            generator.handle(OWNER, _job("fb-task15-003"))
        self.assertEqual(caught.exception.error_code, "facebook_source_url_invalid")
        self.assertEqual(repo.drafts, [])


if __name__ == "__main__":
    unittest.main()
