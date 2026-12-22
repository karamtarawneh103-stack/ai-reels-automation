import unittest
from pathlib import Path
import requests
from unittest.mock import Mock, patch

import sys
from pathlib import Path

# The single-pipeline modules now live in legacy/; keep importing them by their original names.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "legacy"))

import video_source_manager as sources


class VideoSourceLicenseTests(unittest.TestCase):
    def _response(self, license_name, artist="Example Creator"):
        return {
            "query": {
                "pages": {
                    "1": {
                        "title": "File:Example.mp4",
                        "imageinfo": [{
                            "url": "https://upload.wikimedia.org/example.mp4",
                            "size": 1024,
                            "extmetadata": {
                                "LicenseShortName": {"value": license_name},
                                "Artist": {"value": artist},
                                "Credit": {"value": ""},
                                "ImageDescription": {"value": "Example footage"},
                            },
                        }],
                    }
                }
            }
        }

    @patch.object(sources.requests, "get")
    def test_accepts_cc_by_with_creator_and_https_video(self, get):
        response = Mock()
        response.json.return_value = self._response("CC BY 4.0")
        get.return_value = response

        item = sources._metadata("File:Example.mp4")

        self.assertIsNotNone(item)
        self.assertEqual(item["license"], "CC BY 4.0")
        self.assertEqual(item["artist"], "Example Creator")
        self.assertTrue(item["source_page"].startswith("https://"))

    @patch.object(sources.requests, "get")
    def test_rejects_share_alike_license(self, get):
        response = Mock()
        response.json.return_value = self._response("CC BY-SA 4.0")
        get.return_value = response

        self.assertIsNone(sources._metadata("File:Example.mp4"))

    @patch.object(sources.requests, "get")
    def test_rejects_cc_by_without_creator_attribution(self, get):
        response = Mock()
        response.json.return_value = self._response("CC BY 4.0", artist="")
        get.return_value = response

        self.assertIsNone(sources._metadata("File:Example.mp4"))

    @patch.object(sources.requests, "get")
    def test_rejects_non_video_extension(self, get):
        payload = self._response("CC0")
        payload["query"]["pages"]["1"]["imageinfo"][0]["url"] = (
            "https://upload.wikimedia.org/example.jpg"
        )
        response = Mock()
        response.json.return_value = payload
        get.return_value = response

        self.assertIsNone(sources._metadata("File:Example.jpg"))

    def test_frame_hash_parser_counts_unique_frames(self):
        sample = """#format: frame checksums
0, 0, 0, 1, 1024, aaa
0, 1, 1, 1, 1024, bbb
0, 2, 2, 1, 1024, aaa
0, 3, 3, 1, 1024, ccc
"""
        self.assertEqual(
            sources._unique_frame_hashes(sample),
            {"aaa", "bbb", "ccc"},
        )

    def test_query_cleanup_removes_narrative_stopwords(self):
        self.assertEqual(
            sources._clean_query("The Hidden Risk single click can expose your data"),
            "data",
        )

    def test_scene_search_queries_expand_concepts_and_keep_heading(self):
        queries = sources._scene_search_queries({
            "heading": "The Hidden Risk",
            "body": "A single click can expose your private data",
        })
        self.assertIn("data privacy technology", queries)
        self.assertIn("computer password lock", queries)
        self.assertIn("technology computer video", queries)
        self.assertLessEqual(len(queries), 8)

    def test_threat_scene_gets_specific_visual_search_terms(self):
        queries = sources._scene_search_queries({
            "heading": "Threat",
            "body": "A person scrolling their smartphone receives an urgent security text",
        })
        self.assertIn("cybersecurity threat warning", queries)
        self.assertIn("smartphone phishing scam alert", queries)

    @patch.object(sources, "_search")
    def test_search_many_stops_immediately_on_rate_limit(self, search):
        response = Mock()
        response.status_code = 429
        response.headers = {"Retry-After": "1"}
        response.text = "rate limited"
        search.side_effect = sources.WikimediaRateLimited(response)
        with self.assertRaises(sources.WikimediaRateLimited):
            sources._search_many(["first phrase", "second phrase"])
        search.assert_called_once()

    @patch.object(sources.requests, "get")
    def test_pexels_search_uses_authorization_and_portrait_filter(self, get):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"videos": [{"id": 123}]}
        get.return_value = response

        result = sources._pexels_search("cybersecurity", "test-key")

        self.assertEqual(result, [{"id": 123}])
        args, kwargs = get.call_args
        self.assertEqual(args[0], sources.PEXELS_API)
        self.assertEqual(kwargs["headers"]["Authorization"], "test-key")
        self.assertEqual(kwargs["params"]["orientation"], "portrait")

    @patch.object(sources.requests, "get")
    def test_pexels_search_stops_on_rate_limit_without_retry(self, get):
        response = Mock()
        response.status_code = 429
        get.return_value = response

        with self.assertRaises(sources.PexelsRateLimited):
            sources._pexels_search("technology", "test-key")
        get.assert_called_once()

    def test_pexels_file_candidates_accepts_only_https_mp4(self):
        video = {"video_files": [
            {"file_type": "video/mp4", "link": "https://videos.pexels.com/a.mp4",
             "width": 720, "height": 1280, "quality": "hd"},
            {"file_type": "video/webm", "link": "https://videos.pexels.com/a.webm",
             "width": 720, "height": 1280},
            {"file_type": "video/mp4", "link": "http://videos.pexels.com/b.mp4",
             "width": 720, "height": 1280},
            {"file_type": "video/mp4", "link": "https://example.com/c.mp4",
             "width": 720, "height": 1280},
        ]}
        candidates = sources._pexels_file_candidates(video)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["link"], "https://videos.pexels.com/a.mp4")

    @patch.object(sources, "_search")
    def test_search_many_merges_results_and_continues_after_failure(self, search):
        search.side_effect = [
            ["File:A.mp4", "File:B.mp4"],
            requests.Timeout("temporary"),
            ["File:B.mp4", "File:C.mp4"],
        ]
        result = sources._search_many(["first phrase", "second phrase", "third phrase"])
        self.assertEqual(result, ["File:A.mp4", "File:B.mp4", "File:C.mp4"])


if __name__ == "__main__":
    unittest.main()


class PixabaySourceTests(unittest.TestCase):
    @patch.object(sources.requests, "get")
    def test_pixabay_search_sends_video_endpoint_and_caches_response(self, get):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"hits": [{"id": 42, "duration": 12}]}
        get.return_value = response
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            first = sources._pixabay_search("cyber security", "secret-test-key", Path(tmp))
            second = sources._pixabay_search("cyber security", "secret-test-key", Path(tmp))
        self.assertEqual(first, second)
        get.assert_called_once()
        args, kwargs = get.call_args
        self.assertEqual(args[0], sources.PIXABAY_API)
        self.assertEqual(kwargs["params"]["key"], "secret-test-key")
        self.assertEqual(kwargs["params"]["per_page"], 20)

    @patch.object(sources.requests, "get")
    def test_pixabay_search_does_not_retry_rate_limit(self, get):
        response = Mock()
        response.status_code = 429
        get.return_value = response
        with self.assertRaises(sources.PixabayRateLimited):
            sources._pixabay_search("technology", "test-key")
        get.assert_called_once()

    def test_pixabay_file_candidates_accept_portrait_and_landscape_https_mp4_on_pixabay_hosts(self):
        hit = {"videos": {
            "large": {"url": "https://cdn.pixabay.com/video/a.mp4", "width": 1080, "height": 1920, "size": 1000},
            "medium": {"url": "https://cdn.pixabay.com/video/b.mp4", "width": 1920, "height": 1080, "size": 900},
            "small": {"url": "https://example.com/c.mp4", "width": 720, "height": 1280, "size": 500},
            "tiny": {"url": "http://cdn.pixabay.com/video/d.mp4", "width": 360, "height": 640, "size": 200},
        }}
        candidates = sources._pixabay_file_candidates(hit)
        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[0]["quality"], "large")
        self.assertEqual(candidates[1]["quality"], "medium")

    def test_pixabay_cache_ttl_is_24_hours(self):
        self.assertEqual(sources.PIXABAY_CACHE_TTL, 86400)
