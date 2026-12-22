import unittest

import sys
from pathlib import Path

# The single-pipeline modules now live in legacy/; keep importing them by their original names.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "legacy"))

from youtube_publisher import build_metadata


class YouTubePublisherTests(unittest.TestCase):
    def test_builds_short_metadata_from_youtube_fields(self):
        result = build_metadata({
            "yt_title": "عنوان تقني",
            "yt_description": "وصف عربي مفيد",
        })
        self.assertEqual(result["snippet"]["title"], "عنوان تقني")
        self.assertIn("#Shorts", result["snippet"]["description"])
        self.assertEqual(result["snippet"]["categoryId"], "28")
        self.assertEqual(result["status"]["privacyStatus"], "public")

    def test_uses_fallback_fields_and_limits_title(self):
        result = build_metadata({
            "topic": "x" * 130,
            "ig_caption": "شرح مختصر",
        })
        self.assertEqual(len(result["snippet"]["title"]), 100)
        self.assertIn("شرح مختصر", result["snippet"]["description"])


if __name__ == "__main__":
    unittest.main()
