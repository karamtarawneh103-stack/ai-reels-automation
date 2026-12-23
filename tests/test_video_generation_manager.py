import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys
from pathlib import Path

# The single-pipeline modules now live in legacy/; keep importing them by their original names.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "legacy"))

from video_generation_manager import (
    MODEL,
    VideoProviderError,
    generate_agnes_clip,
)


class JsonResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.text = ""

    def json(self):
        return self.payload


class DownloadResponse:
    status_code = 200

    def __init__(self, data=b"x" * 60000):
        self.data = data
        self.ok = True

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        yield self.data


class VideoGenerationManagerTests(unittest.TestCase):
    def test_provider_is_disabled_without_explicit_free_promotion_confirmation(self):
        with patch.dict(os.environ, {
            "AGNES_API_KEY": "test-key",
            "AGNES_FREE_PROMO_CONFIRMED": "false",
        }, clear=False), patch("video_generation_manager.requests.request") as request:
            with self.assertRaisesRegex(VideoProviderError, "AGNES_FREE_PROMO_CONFIRMED"):
                generate_agnes_clip("A moving cinematic scene", Path("unused.mp4"))
            request.assert_not_called()

    def test_missing_api_key_fails_without_network_access(self):
        env = dict(os.environ)
        env.pop("AGNES_API_KEY", None)
        env["AGNES_FREE_PROMO_CONFIRMED"] = "true"
        with patch.dict(os.environ, env, clear=True), patch("video_generation_manager.requests.request") as request:
            with self.assertRaisesRegex(VideoProviderError, "AGNES_API_KEY"):
                generate_agnes_clip("A moving cinematic scene", Path("unused.mp4"))
            request.assert_not_called()

    def test_explicit_full_queue_503_retries_bounded_post_before_enqueue(self):
        full_queue_1 = JsonResponse({"detail": "video queue is full, please retry later"}, 503)
        full_queue_2 = JsonResponse({"detail": "video queue is full, please retry later"}, 503)
        created = JsonResponse({"video_id": "video-after-queue"})
        completed = JsonResponse({
            "status": "completed",
            "url": "https://cdn.example.test/generated-after-queue.mp4",
        })
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "scene.mp4"
            with patch.dict(os.environ, {
                "AGNES_API_KEY": "test-key",
                "AGNES_FREE_PROMO_CONFIRMED": "true",
            }, clear=False), patch(
                "video_generation_manager.requests.request",
                side_effect=[full_queue_1, full_queue_2, created, completed],
            ) as request, patch(
                "video_generation_manager.requests.get",
                return_value=DownloadResponse(),
            ) as download, patch("video_generation_manager.time.sleep") as sleep:
                manifest = generate_agnes_clip(
                    "A realistic moving technology scene",
                    output,
                    seconds=5,
                    aspect_ratio="9:16",
                    seed=456,
                )

            self.assertTrue(output.exists())
            self.assertEqual(manifest["video_id"], "video-after-queue")
            self.assertEqual(request.call_count, 4)
            self.assertEqual(
                [call.args[0] for call in request.call_args_list],
                ["POST", "POST", "POST", "GET"],
            )
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 60, 2])
            download.assert_called_once()

    def test_non_queue_full_post_503_is_not_retried(self):
        unavailable = JsonResponse({"detail": "upstream service unavailable"}, 503)
        with patch.dict(os.environ, {
            "AGNES_API_KEY": "test-key",
            "AGNES_FREE_PROMO_CONFIRMED": "true",
        }, clear=False), patch(
            "video_generation_manager.requests.request",
            return_value=unavailable,
        ) as request:
            with self.assertRaisesRegex(VideoProviderError, "HTTP 503"):
                generate_agnes_clip(
                    "A realistic moving technology scene", Path("unused.mp4")
                )
            request.assert_called_once()

    def test_agnes_flash_creates_polls_and_downloads_vertical_video(self):
        created = JsonResponse({"video_id": "video-test-123"})
        completed = JsonResponse({
            "status": "completed",
            "url": "https://cdn.example.test/generated.mp4",
        })
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "scene.mp4"
            with patch.dict(os.environ, {
                "AGNES_API_KEY": "test-key",
                "AGNES_FREE_PROMO_CONFIRMED": "true",
            }, clear=False), patch(
                "video_generation_manager.requests.request",
                side_effect=[created, completed],
            ) as request, patch(
                "video_generation_manager.requests.get",
                return_value=DownloadResponse(),
            ) as download, patch("video_generation_manager.time.sleep"):
                manifest = generate_agnes_clip(
                    "A realistic moving technology scene",
                    output,
                    seconds=5,
                    aspect_ratio="9:16",
                    seed=123,
                )

            self.assertTrue(output.exists())
            self.assertGreater(output.stat().st_size, 50000)
            self.assertEqual(manifest["model"], MODEL)
            self.assertEqual(manifest["aspect_ratio"], "9:16")
            self.assertEqual(request.call_count, 2)
            create_call = request.call_args_list[0]
            self.assertEqual(create_call.args[0], "POST")
            body = create_call.kwargs["json"]
            self.assertEqual(body["model"], "agnes-video-2.5-flash")
            self.assertEqual(body["size"], "720P")
            self.assertEqual(body["aspect_ratio"], "9:16")
            self.assertEqual(body["seconds"], "5")
            self.assertEqual(body["seed"], 123)
            self.assertEqual(download.call_args.args[0], "https://cdn.example.test/generated.mp4")


if __name__ == "__main__":
    unittest.main()
