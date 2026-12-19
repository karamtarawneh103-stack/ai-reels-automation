import ast
import json
import socket
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from workers.generators.facebook_news_generator import SarayaNewsFetcher
from workers.generators.gemini_client import GeminiCallBudget, GeminiClient
from workers.generators.instagram_reels_generator import WikimediaCommonsClient

OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 19, 7, 5, tzinfo=ZoneInfo("Asia/Amman"))


class FakeRepository:
    def list_publish_jobs(self, owner_user_id, limit=100):
        return [{
            "id": "job-1",
            "owner_user_id": owner_user_id,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "updated_at": NOW.isoformat(),
        }]


class FakeResponse:
    def __init__(self, payload=None, text="", status=200):
        self.payload = payload
        self.text = text
        self.status_code = status

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, *, get_responses=None, post_response=None):
        self.get_responses = list(get_responses or [])
        self.post_response = post_response or FakeResponse({
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": '{"ok":true}'}]},
            }]
        })
        self.get_calls = []
        self.post_calls = []

    def get(self, url, **kwargs):
        self.get_calls.append((url, kwargs))
        return self.get_responses.pop(0)

    def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs))
        return self.post_response


class GeneratorNetworkGuardTests(unittest.TestCase):
    def test_mock_http_clients_work_with_all_socket_access_blocked(self):
        saraya_html = """
        <script type="application/ld+json">
        {"@type":"NewsArticle","headline":"Official article title","url":"https://www.sarayanews.com/article/1001","description":"Summary","articleBody":"A sufficiently long source article body for a mocked offline test."}
        </script>
        """
        saraya_session = FakeSession(get_responses=[FakeResponse(text=saraya_html)])
        wikimedia_payload = {
            "query": {
                "pages": [{
                    "title": "File:sample.mp4",
                    "imageinfo": [{
                        "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/sample.mp4",
                        "mime": "video/mp4",
                        "size": 1024,
                        "extmetadata": {
                            "LicenseShortName": {"value": "CC BY 4.0"},
                            "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
                            "Artist": {"value": "Author"},
                            "Credit": {"value": "Author"},
                        },
                    }],
                }]
            }
        }
        wikimedia_session = FakeSession(get_responses=[FakeResponse(payload=wikimedia_payload)])
        gemini_session = FakeSession()
        budget = GeminiCallBudget(FakeRepository(), now=NOW)
        gemini = GeminiClient(
            api_key="test-only",
            model="gemini-3.8-flash",
            session=gemini_session,
            budget=budget,
        )

        with patch.object(socket, "socket", side_effect=AssertionError("Network access blocked in this test")):
            articles = SarayaNewsFetcher(session=saraya_session, max_detail_pages=0).fetch_recent_articles()
            candidates = WikimediaCommonsClient(session=wikimedia_session).search_videos("office scene")
            result = gemini.generate_json(
                owner_user_id=OWNER,
                job={
                    "id": "job-1",
                    "target_key": "facebook_news_generate",
                    "attempts": 1,
                },
                prompt="Return JSON only.",
                response_schema={"type": "OBJECT"},
            )

        self.assertEqual(len(articles), 1)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(saraya_session.get_calls), 1)
        self.assertEqual(len(wikimedia_session.get_calls), 1)
        self.assertEqual(len(gemini_session.post_calls), 1)

    def test_generator_sources_import_no_prohibited_provider_or_video_platform(self):
        root = Path(__file__).resolve().parents[1] / "workers" / "generators"
        forbidden = {"agnes", "pixabay", "pexels", "youtube"}
        for source in root.glob("*.py"):
            tree = ast.parse(source.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0].lower() for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [(node.module or "").split(".")[0].lower()]
                else:
                    continue
                self.assertFalse(forbidden.intersection(names), f"Forbidden provider import in {source.name}")
            content = source.read_text(encoding="utf-8").lower()
            for name in forbidden:
                self.assertNotIn(name, content, f"Forbidden provider reference in {source.name}")


if __name__ == "__main__":
    unittest.main()
