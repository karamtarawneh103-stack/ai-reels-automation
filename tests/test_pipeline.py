import unittest
from unittest.mock import patch

import sys
from pathlib import Path

# The single-pipeline modules now live in legacy/; keep importing them by their original names.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "legacy"))

from pipeline import build_caption, fetch_content_history, resolve_video_url
from youtube_publisher import build_metadata


class FakeResponse:
    def __init__(self, data):
        self.data = data


class FakeQuery:
    def __init__(self, data=None):
        self.data = data or []
        self.filters = []
        self.orders = []
        self.limits = []

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def like(self, column, value):
        self.filters.append(("like", column, value))
        return self

    def order(self, column, desc=False):
        self.orders.append((column, desc))
        return self

    def limit(self, count):
        self.limits.append(count)
        return self

    def execute(self):
        return FakeResponse(self.data)


class FakeSupabase:
    def __init__(self, data=None):
        self.query = FakeQuery(data)

    def table(self, _name):
        return self.query


class PipelineHelperTests(unittest.TestCase):
    def test_target_job_fetch_is_direct_and_bounded(self):
        supabase = FakeSupabase([{"job_id": "job-123"}])
        result = fetch_content_history(supabase, target_job_id="job-123")
        self.assertEqual(result, [{"job_id": "job-123"}])
        self.assertEqual(supabase.query.filters, [("job_id", "job-123")])
        self.assertEqual(supabase.query.limits, [1])
        self.assertEqual(supabase.query.orders, [])

    def test_fallback_fetch_is_newest_first_and_bounded(self):
        supabase = FakeSupabase([])
        result = fetch_content_history(supabase)
        self.assertEqual(result, [])
        self.assertEqual(supabase.query.orders, [("created_at", True)])
        self.assertEqual(supabase.query.limits, [100])
        self.assertEqual(supabase.query.filters, [("like", "angle", "Modern Standard Arabic spoken educational Reel; footage_source=%; version=5")])


    def test_scheduled_category_filter_is_applied(self):
        supabase = FakeSupabase([])
        with patch.dict("os.environ", {"PUBLISH_CATEGORY": "services_ad"}):
            fetch_content_history(supabase)
        self.assertIn(("category", "services_ad"), supabase.query.filters)

    def test_resolve_video_url_accepts_https(self):
        url = "https://storage.example/reel.mp4?token=example"
        self.assertEqual(resolve_video_url({"final_video_url": url}), url)

    def test_resolve_video_url_rejects_http_and_missing_url(self):
        for value in ("http://storage.example/reel.mp4", "", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    resolve_video_url({"final_video_url": value})

    def test_caption_uses_topic_fallback_and_respects_limit(self):
        self.assertEqual(build_caption({"topic": "AI security"}), "AI security")
        self.assertEqual(build_caption({"ig_caption": "x" * 2300}), "x" * 2200)

    def test_caption_rejects_empty_content(self):
        with self.assertRaises(ValueError):
            build_caption({})

    
    def test_youtube_metadata_uses_arabic_title_and_shorts_tag(self):
        result = build_metadata({
            "yt_title": "عنوان تقني",
            "yt_description": "وصف عربي مفيد",
        })
        self.assertEqual(result["snippet"]["title"], "عنوان تقني")
        self.assertIn("#Shorts", result["snippet"]["description"])
        self.assertEqual(result["snippet"]["categoryId"], "28")
        self.assertEqual(result["status"]["privacyStatus"], "public")

    def test_youtube_metadata_fallback_and_title_limit(self):
        result = build_metadata({
            "topic": "x" * 130,
            "ig_caption": "شرح مختصر",
        })
        self.assertEqual(len(result["snippet"]["title"]), 100)
        self.assertIn("شرح مختصر", result["snippet"]["description"])


if __name__ == "__main__":
    unittest.main()
