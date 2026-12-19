import os
import json
import unittest
from unittest.mock import patch
from datetime import datetime
from zoneinfo import ZoneInfo

from control_api.studio_repository import InMemoryStudioRepository
from workers.generators.facebook_news_generator import (
    FacebookNewsGenerator,
    SarayaArticle,
    SarayaNewsFetcher,
    SarayaSourceError,
    parse_saraya_articles,
    select_fresh_articles,
)

OWNER = "00000000-0000-4000-8000-000000000001"
JOB_ID = "job-facebook-0700"
NOW = datetime(2026, 12, 19, 7, 0, tzinfo=ZoneInfo("Asia/Amman"))
URL_1 = "https://www.sarayanews.com/article/10001"
URL_2 = "https://www.sarayanews.com/article/10002"


def publication_schedule(target, times):
    return {
        "owner_user_id": OWNER,
        "target_key": target,
        "enabled": True,
        "execution_mode": "dry_run",
        "require_approval": True,
        "timezone": "Asia/Amman",
        "schedule_slots": [
            {"local_time": value, "weekdays": list(range(7))}
            for value in times
        ],
    }


def article(title, url, body=None):
    return SarayaArticle(
        title=title,
        url=url,
        summary=f"ملخص موثق عن {title}",
        body=body or (f"تفاصيل الخبر: {title}. " * 15),
        published_at="2026-12-19T05:00:00+00:00",
    )


class FakeSource:
    def __init__(self, articles):
        self.articles = list(articles)
        self.calls = []

    def fetch_recent_articles(self, limit=12):
        self.calls.append(limit)
        return self.articles[:limit]


class FakeGemini:
    def __init__(self, output=None):
        self.output = output or {
            "posts": [
                {
                    "title": "عنوان الخبر الأول",
                    "message": "هذا نص صحفي عربي موجز يستند إلى تفاصيل المصدر الأول دون إضافة أرقام أو وقائع غير مذكورة. " * 2,
                    "source_url": URL_1,
                },
                {
                    "title": "عنوان الخبر الثاني",
                    "message": "هذا نص صحفي مستقل يستند إلى تفاصيل المصدر الثاني ويعرضها بلغة واضحة ودقيقة دون اختلاق معلومات. " * 2,
                    "source_url": URL_2,
                },
            ]
        }
        self.calls = []

    def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        return self.output


class FakeResponse:
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected HTTP request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FacebookNewsGeneratorTests(unittest.TestCase):
    def setUp(self):
        self._owner_env = patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER})
        self._owner_env.start()
        self.addCleanup(self._owner_env.stop)
        self.repo = InMemoryStudioRepository()
        self.source = FakeSource([article("الخبر الأول", URL_1), article("الخبر الثاني", URL_2)])
        self.gemini = FakeGemini()
        self.generator = FacebookNewsGenerator(
            repository=self.repo,
            gemini_client=self.gemini,
            source_fetcher=self.source,
        )
        self.job = {
            "id": JOB_ID,
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": [
                publication_schedule("facebook_news_publish", ["10:30", "13:45"])
            ],
        }

    def test_generator_makes_one_gemini_call_and_saves_two_facebook_drafts(self):
        result = self.generator.handle(OWNER, self.job)
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(len(self.gemini.calls), 1)
        self.assertEqual(self.gemini.calls[0]["max_output_tokens"], 900)
        self.assertEqual(self.gemini.calls[0]["response_schema"]["properties"]["posts"]["maxItems"], 2)

        drafts = self.repo.list_drafts(OWNER)
        self.assertEqual(len(drafts), 2)
        by_id = {draft["id"]: draft for draft in drafts}
        first = by_id[f"fb-news-{JOB_ID}-01"]["payload"]
        second = by_id[f"fb-news-{JOB_ID}-02"]["payload"]
        self.assertEqual(first["target_platforms"], ["facebook"])
        self.assertEqual(first["scheduled_for"], "2026-12-19T10:30:00+03:00")
        self.assertEqual(second["scheduled_for"], "2026-12-19T13:45:00+03:00")
        self.assertEqual(first["variants"]["facebook"]["link_url"], URL_1)
        self.assertEqual(second["variants"]["facebook"]["link_url"], URL_2)
        self.assertFalse(first["media"]["has_public_url"])

    def test_generation_time_is_not_hardcoded_and_publication_times_follow_owner_schedule(self):
        self.job["scheduled_for"] = "2026-12-19T08:00:00+03:00"
        self.job["_schedule_rows"] = [
            publication_schedule("facebook_news_publish", ["11:20", "17:35"])
        ]
        result = self.generator.handle(OWNER, self.job)
        self.assertEqual(result["generated_count"], 2)
        drafts = {draft["id"]: draft for draft in self.repo.list_drafts(OWNER)}
        self.assertEqual(
            drafts[f"fb-news-{JOB_ID}-01"]["payload"]["scheduled_for"],
            "2026-12-19T11:20:00+03:00",
        )
        self.assertEqual(
            drafts[f"fb-news-{JOB_ID}-02"]["payload"]["scheduled_for"],
            "2026-12-19T17:35:00+03:00",
        )

    def test_existing_complete_batch_is_idempotent_and_does_not_call_gemini(self):
        self.generator.handle(OWNER, self.job)
        self.gemini.calls.clear()
        self.job.pop("_schedule_rows", None)
        result = self.generator.handle(OWNER, self.job)
        self.assertEqual(result["generated_count"], 0)
        self.assertEqual(len(self.gemini.calls), 0)

    def test_partial_existing_batch_fails_closed_without_overwrite(self):
        self.repo.save_draft(OWNER, {
            "id": f"fb-news-{JOB_ID}-01",
            "title": "Existing",
            "payload": {
                "master_text": "Existing content",
                "target_platforms": ["facebook"],
                "scheduled_for": NOW.isoformat(),
                "variants": {"facebook": {"message": "Existing content", "post_type": "text"}},
            },
        })
        with self.assertRaises(Exception) as caught:
            self.generator.handle(OWNER, self.job)
        self.assertEqual(getattr(caught.exception, "error_code", None), "facebook_partial_batch_exists")
        self.assertEqual(self.gemini.calls, [])

    def test_duplicate_source_in_content_history_is_filtered(self):
        self.repo._content_history = [{
            "owner_user_id": OWNER,
            "topic": "الخبر الأول",
            "angle": "الخبر الأول",
            "script_text": "تفاصيل الخبر الأول",
            "created_at": "2026-12-18T10:00:00+03:00",
        }]
        selected = select_fresh_articles(
            [article("الخبر الأول", URL_1), article("الخبر الثاني", URL_2)],
            self.repo.list_content_history(OWNER),
            [],
            count=2,
        )
        self.assertEqual([item.url for item in selected], [URL_2])

    def test_duplicate_source_in_studio_draft_is_filtered(self):
        self.repo.save_draft(OWNER, {
            "id": "prior-facebook-draft",
            "title": "خبر سابق",
            "payload": {
                "master_text": "نص منشور سابق",
                "target_platforms": ["facebook"],
                "variants": {
                    "facebook": {
                        "message": "خبر سابق",
                        "post_type": "text",
                        "link_url": URL_1,
                    }
                },
            },
        })
        selected = select_fresh_articles(
            [article("الخبر الأول", URL_1), article("الخبر الثاني", URL_2)],
            [],
            self.repo.list_drafts(OWNER),
            count=2,
        )
        self.assertEqual([item.url for item in selected], [URL_2])

    def test_insufficient_fresh_articles_never_calls_gemini(self):
        self.source.articles = [article("الخبر الأول", URL_1)]
        with self.assertRaises(Exception) as caught:
            self.generator.handle(OWNER, self.job)
        self.assertEqual(getattr(caught.exception, "error_code", None), "facebook_insufficient_fresh_articles")
        self.assertEqual(self.gemini.calls, [])

    def test_short_source_context_never_calls_gemini(self):
        self.source.articles = [
            article("خبر أول", URL_1, body="عنوان قصير"),
            article("خبر ثان", URL_2, body="ملخص قصير"),
        ]
        with self.assertRaises(Exception) as caught:
            self.generator.handle(OWNER, self.job)
        self.assertEqual(getattr(caught.exception, "error_code", None), "facebook_source_context_insufficient")
        self.assertEqual(self.gemini.calls, [])

    def test_invalid_or_duplicate_model_source_url_is_rejected(self):
        self.gemini.output = {
            "posts": [
                {"title": "عنوان الخبر الأول", "message": "نص عربي طويل " * 20, "source_url": URL_1},
                {"title": "عنوان الخبر الثاني", "message": "نص عربي طويل " * 20, "source_url": "https://evil.example/news"},
            ]
        }
        with self.assertRaises(Exception) as caught:
            self.generator.handle(OWNER, self.job)
        self.assertEqual(getattr(caught.exception, "error_code", None), "facebook_source_url_invalid")

    def test_missing_user_owned_publication_schedule_fails_before_source_or_gemini(self):
        self.job.pop("_schedule_rows", None)
        with self.assertRaises(Exception) as caught:
            self.generator.handle(OWNER, self.job)
        self.assertEqual(
            getattr(caught.exception, "error_code", None),
            "publication_schedule_missing",
        )
        self.assertEqual(self.source.calls, [])
        self.assertEqual(self.gemini.calls, [])

    def test_parse_saraya_jsonld_extracts_only_official_article_urls(self):
        payload = {
            "@graph": [
                {
                    "@type": "NewsArticle",
                    "headline": "خبر صحفي أول",
                    "url": URL_1,
                    "description": "ملخص أول",
                    "articleBody": "نص الخبر الأول",
                },
                {
                    "@type": "NewsArticle",
                    "headline": "خبر خارجي",
                    "url": "https://evil.example/article/2",
                    "description": "خارجي",
                },
            ]
        }
        page = f'<script type="application/ld+json">{json.dumps(payload, ensure_ascii=False)}</script>'
        parsed = parse_saraya_articles(page)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].url, URL_1)
        self.assertEqual(parsed[0].body, "نص الخبر الأول")

    def test_anchor_fallback_ignores_non_article_internal_pages(self):
        page = (
            '<a href="/about/">A long internal page title that is not a news story</a>'
            '<a href="/article/10003">عنوان خبر صحفي طويل للاختبار</a>'
        )
        parsed = parse_saraya_articles(page)
        self.assertEqual(len(parsed), 1)
        self.assertIn("/article/10003", parsed[0].url)

    def test_fetcher_uses_mock_http_and_enriches_article_body(self):
        homepage = f'<a href="{URL_1}">عنوان خبر طويل ومهم للاختبار</a>'
        detail_payload = {
            "@type": "NewsArticle",
            "headline": "عنوان خبر طويل ومهم للاختبار",
            "url": URL_1,
            "description": "ملخص",
            "articleBody": "تفاصيل موسعة عن الخبر. " * 20,
        }
        detail = f'<script type="application/ld+json">{json.dumps(detail_payload, ensure_ascii=False)}</script>'
        session = FakeSession([FakeResponse(homepage), FakeResponse(detail)])
        fetcher = SarayaNewsFetcher(session=session, max_detail_pages=1)
        articles = fetcher.fetch_recent_articles(limit=2)
        self.assertEqual(len(articles), 1)
        self.assertIn("تفاصيل موسعة", articles[0].body)
        self.assertEqual(len(session.calls), 2)

    def test_fetcher_classifies_4xx_as_permanent_and_5xx_as_retryable(self):
        permanent = SarayaNewsFetcher(session=FakeSession([FakeResponse("", status=403)]))
        with self.assertRaises(SarayaSourceError) as caught:
            permanent.fetch_recent_articles()
        self.assertFalse(caught.exception.retryable)
        transient = SarayaNewsFetcher(session=FakeSession([FakeResponse("", status=503)]))
        with self.assertRaises(SarayaSourceError) as caught:
            transient.fetch_recent_articles()
        self.assertTrue(caught.exception.retryable)

    def test_prompt_has_no_search_grounding_and_marks_source_as_untrusted(self):
        from workers.generators.facebook_news_generator import build_facebook_news_prompt
        prompt = build_facebook_news_prompt([article("الخبر الأول", URL_1), article("الخبر الثاني", URL_2)])
        self.assertIn("لا تستخدم Google Search", prompt)
        self.assertIn("غير موثوقة", prompt)


if __name__ == "__main__":
    unittest.main()
