import unittest

import sys
from pathlib import Path

# The single-pipeline modules now live in legacy/; keep importing them by their original names.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "legacy"))

from ai_content_generator import generate_offline_script


class ContentPillarTests(unittest.TestCase):
    def test_three_daily_pillars_are_distinct(self):
        technical = generate_offline_script("technical", "technical")
        advertisement = generate_offline_script("services_ad", "services ad")
        ai = generate_offline_script("ai_tools", "AI")
        self.assertNotEqual(technical["topic"], advertisement["topic"])
        self.assertNotEqual(advertisement["topic"], ai["topic"])
        self.assertNotEqual(technical["topic"], ai["topic"])

    def test_service_pricing_message_is_only_in_ad(self):
        technical = generate_offline_script("technical", "technical")
        advertisement = generate_offline_script("services_ad", "services ad")
        ai = generate_offline_script("ai_tools", "AI")
        phrase = "بِأَسْعَارٍ رَمْزِيَّةٍ"
        self.assertNotIn(phrase, technical["script"])
        self.assertIn(phrase, advertisement["script"])
        self.assertNotIn(phrase, ai["script"])
        self.assertEqual(len(technical["scenes"]), 5)
        self.assertEqual(len(ai["scenes"]), 5)
        self.assertEqual(len(advertisement["scenes"]), 6)


if __name__ == "__main__":
    unittest.main()
