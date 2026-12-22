"""YouTube scheduled publisher Dry Run must remain completely offline."""
import unittest
from unittest.mock import patch

from workers.publishers.factory import build_publish_handlers
from workers.runner import ALLOWED_TARGET_KEYS, PUBLISH_TARGETS


OWNER_ID = "b969d0e5-035d-40db-a38f-3e3dda783936"


class YouTubeScheduledDryRunTests(unittest.TestCase):
    def test_youtube_publish_target_is_registered(self):
        self.assertIn("youtube_video_publish", ALLOWED_TARGET_KEYS)
        self.assertIn("youtube_video_publish", PUBLISH_TARGETS)

    def test_factory_youtube_dry_run_never_creates_http_client(self):
        handlers = build_publish_handlers(
            repository=object(),
            owner_user_id=OWNER_ID,
            allowed_owner_ids=[OWNER_ID],
        )
        job = {
            "target_key": "youtube_video_publish",
            "execution_mode": "dry_run",
            "payload": {
                "title": "HT STUDIO offline test",
                "description": "Dry Run only",
                "privacy_status": "private",
            },
            "video_bytes": b"sample-video",
            "mime_type": "video/mp4",
            "user_confirmed": False,
        }
        with patch("httpx.AsyncClient", side_effect=AssertionError("HTTP must not be initialized")):
            result = handlers["youtube_video_publish"](job)
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertIs(result["network_called"], False)
        self.assertEqual(result["execution_mode"], "dry_run")


if __name__ == "__main__":
    unittest.main()
