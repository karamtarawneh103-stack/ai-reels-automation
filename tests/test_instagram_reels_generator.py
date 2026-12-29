import os
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

from control_api.studio_repository import InMemoryStudioRepository
from workers.generators.instagram_reels_generator import (
    FFmpegReelRenderer,
    InstagramReelsGenerator,
    ReelArtifactError,
    WikimediaCommonsClient,
    WikimediaError,
    WikimediaVideoCandidate,
    create_original_music,
    download_wikimedia_only_scene_videos,
    generate_reel_artifact,
    instagram_publication_times,
    is_allowed_wikimedia_candidate,
)
from workers.generators.offline_reel_scripts import (
    OFFLINE_SCRIPT_BANK,
    select_offline_reel_scripts,
    tashkeel_ratio,
)

OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 19, 7, 0, tzinfo=ZoneInfo("Asia/Amman"))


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


def candidate(index=1, license_name="CC BY 4.0", license_url="https://creativecommons.org/licenses/by/4.0/"):
    return WikimediaVideoCandidate(
        title=f"File:scene_{index}.mp4",
        source_page_url=f"https://commons.wikimedia.org/wiki/File:scene_{index}.mp4",
        download_url=f"https://upload.wikimedia.org/wikipedia/commons/a/a1/scene_{index}.mp4",
        mime_type="video/mp4",
        size_bytes=2048,
        license_short_name=license_name,
        license_url=license_url,
        artist="Example Author",
        credit="Example Author",
        description="A video scene",
    )


class FakeWikimediaClient:
    def __init__(self):
        self.search_calls = []
        self.download_calls = []
        self.index = 0

    def search_videos(self, query, limit=10):
        self.search_calls.append((query, limit))
        self.index += 1
        return [candidate(self.index)]

    def download_video(self, item, destination):
        self.download_calls.append((item, str(destination)))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"mock-video-bytes")
        return str(destination)


class FakeVoiceGenerator:
    def __init__(self):
        self.calls = []

    def generate(self, narration, output_path):
        output_path = Path(output_path)
        output_path.write_bytes(b"mock-voice")
        self.calls.append((narration, str(output_path)))
        return str(output_path)


class FakeRenderer:
    def __init__(self):
        self.calls = []

    def render(self, *, workdir, scenes, clip_paths, voiceover_path, music_path, output_path):
        self.calls.append({
            "workdir": str(workdir),
            "scenes": list(scenes),
            "clip_paths": [str(path) for path in clip_paths],
            "voiceover_path": str(voiceover_path),
            "music_path": str(music_path),
        })
        output_path.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 220_000)
        return {
            "duration_sec": 32.5,
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
            "size_bytes": output_path.stat().st_size,
        }


class FakeResponse:
    def __init__(self, payload=None, status=200, content=b""):
        self.payload = payload
        self.status_code = status
        self.content = content
        self.headers = {"Content-Length": str(len(content))}

    def json(self):
        return self.payload

    def iter_content(self, chunk_size=1024):
        yield self.content


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


class InstagramReelsGeneratorTests(unittest.TestCase):
    def setUp(self):
        self._owner_env = patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER})
        self._owner_env.start()
        self.addCleanup(self._owner_env.stop)
        self.repo = InMemoryStudioRepository()
        self.wikimedia = FakeWikimediaClient()
        self.voice = FakeVoiceGenerator()
        self.renderer = FakeRenderer()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.generator = InstagramReelsGenerator(
            repository=self.repo,
            wikimedia_client=self.wikimedia,
            voice_generator=self.voice,
            renderer=self.renderer,
            workdir_root=self.temp.name,
        )
        self.job = {
            "id": "job-instagram-run1",
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_generate",
            "attempts": 1,
            "scheduled_for": NOW.isoformat(),
            "_schedule_rows": [
                publication_schedule("instagram_reels_publish", ["10:30", "13:45", "17:20"])
            ],
        }

    def test_offline_script_bank_has_27_unique_vowelled_five_scene_scripts(self):
        self.assertEqual(len(OFFLINE_SCRIPT_BANK), 27)
        self.assertEqual(len({item["script_id"] for item in OFFLINE_SCRIPT_BANK}), 27)
        for item in OFFLINE_SCRIPT_BANK:
            self.assertGreaterEqual(tashkeel_ratio(item["narration"]), 0.55)
            self.assertEqual(len(item["scenes"]), 5)
        self.assertEqual(len(select_offline_reel_scripts([], [], count=3)), 3)

    def test_three_reels_use_independent_workdirs_wikimedia_only_and_no_gemini(self):
        result = self.generator.handle(OWNER, self.job)
        self.assertEqual(result["status"], "dry_run_completed")
        self.assertEqual(result["generated_count"], 3)
        self.assertEqual(len(self.wikimedia.search_calls), 15)
        self.assertEqual(len(self.wikimedia.download_calls), 15)
        self.assertEqual(
            len({call[0].download_url for call in self.wikimedia.download_calls}),
            15,
        )
        self.assertEqual(len(self.voice.calls), 3)
        self.assertEqual(len(self.renderer.calls), 3)

        workdirs = [Path(item["workdir"]) for item in result["artifacts"]]
        self.assertEqual(len(set(workdirs)), 3)
        for index, artifact in enumerate(result["artifacts"], start=1):
            workdir = workdirs[index - 1]
            self.assertTrue((workdir / "final_reel.mp4").is_file())
            self.assertTrue((workdir / "manifest.json").is_file())
            self.assertTrue((workdir / "attribution.json").is_file())
            self.assertEqual(len(list((workdir / "assets").glob("scene_*"))), 5)
            manifest = json.loads((workdir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["assets"]), 5)
            self.assertTrue(all("CC BY" in asset["license_short_name"] for asset in manifest["assets"]))
            self.assertTrue(all(asset["attribution"] for asset in manifest["assets"]))

        drafts = self.repo.list_drafts(OWNER)
        self.assertEqual(len(drafts), 3)
        scheduled = sorted(draft["payload"]["scheduled_for"] for draft in drafts)
        self.assertEqual(scheduled, [
            "2026-12-19T10:30:00+03:00",
            "2026-12-19T13:45:00+03:00",
            "2026-12-19T17:20:00+03:00",
        ])
        for draft in drafts:
            payload = draft["payload"]
            self.assertEqual(payload["target_platforms"], ["instagram"])
            self.assertEqual(payload["media"]["media_type"], "video")
            self.assertFalse(payload["media"]["has_public_url"])
            self.assertEqual(payload["variants"]["instagram"]["post_type"], "reel")

    def test_offline_script_selection_skips_topics_in_history_and_existing_drafts(self):
        history = [{"topic": OFFLINE_SCRIPT_BANK[0]["topic"]}]
        drafts = [{"title": OFFLINE_SCRIPT_BANK[1]["topic"], "payload": {"master_text": ""}}]
        selected = select_offline_reel_scripts(history, drafts, count=3)
        selected_ids = [item["script_id"] for item in selected]
        self.assertNotIn(OFFLINE_SCRIPT_BANK[0]["script_id"], selected_ids)
        self.assertNotIn(OFFLINE_SCRIPT_BANK[1]["script_id"], selected_ids)
        self.assertEqual(len(selected), 3)

    def test_ffmpeg_renderer_fails_closed_when_tools_are_unavailable(self):
        from unittest.mock import patch
        renderer = FFmpegReelRenderer()
        with patch("workers.generators.instagram_reels_generator.shutil.which", return_value=None):
            with self.assertRaises(ReelArtifactError) as caught:
                renderer.render(
                    workdir=Path(self.temp.name),
                    scenes=[{}] * 5,
                    clip_paths=[Path("missing.mp4")] * 5,
                    voiceover_path=Path("voice.mp3"),
                    music_path=Path("music.wav"),
                    output_path=Path(self.temp.name) / "out.mp4",
                )
        self.assertEqual(caught.exception.error_code, "ffmpeg_unavailable")

    def test_complete_batch_is_idempotent_and_does_not_download_again(self):
        self.generator.handle(OWNER, self.job)
        before = (len(self.wikimedia.download_calls), len(self.voice.calls), len(self.renderer.calls))
        self.job.pop("_schedule_rows", None)
        result = self.generator.handle(OWNER, self.job)
        after = (len(self.wikimedia.download_calls), len(self.voice.calls), len(self.renderer.calls))
        self.assertEqual(result["generated_count"], 0)
        self.assertEqual(before, after)

    def test_partial_batch_fails_closed(self):
        self.repo.save_draft(OWNER, {
            "id": "ig-reel-job-instagram-run1-01",
            "title": "Existing",
            "payload": {
                "master_text": "existing",
                "target_platforms": ["instagram"],
                "scheduled_for": NOW.isoformat(),
                "variants": {"instagram": {"caption": "existing", "post_type": "reel"}},
            },
        })
        with self.assertRaises(Exception) as caught:
            self.generator.handle(OWNER, self.job)
        self.assertEqual(getattr(caught.exception, "error_code", None), "instagram_partial_batch_exists")
        self.assertEqual(self.wikimedia.download_calls, [])

    def test_offline_bank_exhaustion_fails_without_network(self):
        self.repo._content_history = [
            {"owner_user_id": OWNER, "topic": item["topic"], "script_text": item["narration"]}
            for item in OFFLINE_SCRIPT_BANK
        ]
        with self.assertRaises(Exception) as caught:
            self.generator.handle(OWNER, self.job)
        self.assertEqual(getattr(caught.exception, "error_code", None), "instagram_offline_script_bank_exhausted")
        self.assertEqual(self.wikimedia.search_calls, [])

    def test_any_generation_time_uses_custom_owner_publication_slots(self):
        generation_time = datetime.fromisoformat("2026-12-19T08:00:00+03:00")
        result = instagram_publication_times(
            generation_time,
            [publication_schedule("instagram_reels_publish", ["11:20", "14:45", "18:30"])],
            OWNER,
        )
        self.assertEqual(
            [item.isoformat() for item in result],
            [
                "2026-12-19T11:20:00+03:00",
                "2026-12-19T14:45:00+03:00",
                "2026-12-19T18:30:00+03:00",
            ],
        )

    def test_missing_user_owned_publication_schedule_fails_before_download(self):
        self.job.pop("_schedule_rows", None)
        with self.assertRaises(Exception) as caught:
            self.generator.handle(OWNER, self.job)
        self.assertEqual(
            getattr(caught.exception, "error_code", None),
            "publication_schedule_missing",
        )
        self.assertEqual(self.wikimedia.search_calls, [])

    def test_licence_filter_rejects_nc_nd_and_non_wikimedia_urls(self):
        self.assertFalse(is_allowed_wikimedia_candidate(candidate(1, "CC BY-NC 4.0", "https://creativecommons.org/licenses/by-nc/4.0/")))
        self.assertFalse(is_allowed_wikimedia_candidate(candidate(2, "CC BY-ND 4.0", "https://creativecommons.org/licenses/by-nd/4.0/")))
        self.assertFalse(is_allowed_wikimedia_candidate(candidate(4, "CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/")))
        bad = candidate(3)
        bad = WikimediaVideoCandidate(**{**bad.__dict__, "download_url": "https://example.com/scene.mp4"})
        self.assertFalse(is_allowed_wikimedia_candidate(bad))

    def test_wikimedia_search_filters_license_and_video_type(self):
        pages = [
            {
                "title": "File:valid.mp4",
                "imageinfo": [{
                    "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/valid.mp4",
                    "mime": "video/mp4",
                    "size": 2048,
                    "extmetadata": {
                        "LicenseShortName": {"value": "CC BY 4.0"},
                        "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
                        "Artist": {"value": "Author"},
                        "Credit": {"value": "Author"},
                    },
                }],
            },
            {
                "title": "File:noncommercial.mp4",
                "imageinfo": [{
                    "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/nc.mp4",
                    "mime": "video/mp4",
                    "size": 2048,
                    "extmetadata": {
                        "LicenseShortName": {"value": "CC BY-NC 4.0"},
                        "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-nc/4.0/"},
                        "Artist": {"value": "Author"},
                    },
                }],
            },
            {
                "title": "File:photo.jpg",
                "imageinfo": [{
                    "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/photo.jpg",
                    "mime": "image/jpeg",
                    "size": 2048,
                    "extmetadata": {},
                }],
            },
        ]
        session = FakeSession([FakeResponse({"query": {"pages": pages}})])
        client = WikimediaCommonsClient(session=session)
        found = client.search_videos("technology office", limit=10)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].title, "File:valid.mp4")
        self.assertIn("gsrnamespace", session.calls[0][1]["params"])

    def test_wikimedia_download_writes_only_to_workdir(self):
        item = candidate()
        session = FakeSession([FakeResponse(content=b"video-bytes")])
        client = WikimediaCommonsClient(session=session)
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "assets" / "clip.mp4"
            saved = Path(client.download_video(item, destination))
            self.assertTrue(saved.is_file())
            self.assertEqual(saved.read_bytes(), b"video-bytes")

    def test_download_rejects_unlicensed_candidate_before_http(self):
        bad = candidate(license_name="CC BY-NC 4.0", license_url="https://creativecommons.org/licenses/by-nc/4.0/")
        session = FakeSession([])
        client = WikimediaCommonsClient(session=session)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(WikimediaError):
                client.download_video(bad, Path(directory) / "bad.mp4")
        self.assertEqual(session.calls, [])

    def test_generate_reel_artifact_saves_license_attribution_manifest(self):
        script = OFFLINE_SCRIPT_BANK[0]
        with tempfile.TemporaryDirectory() as directory:
            workdir = Path(directory) / "reel"
            workdir.mkdir()
            assets_dir = workdir / "assets"
            assets_dir.mkdir()
            assets = []
            from workers.generators.instagram_reels_generator import WikimediaVideoAsset
            for index in range(1, 6):
                clip = assets_dir / f"scene_{index:02d}.mp4"
                clip.write_bytes(b"clip")
                assets.append(WikimediaVideoAsset(candidate(index), str(clip)))
            result = generate_reel_artifact(
                workdir=workdir,
                script=script,
                video_assets=assets,
                voice_generator=FakeVoiceGenerator(),
                renderer=FakeRenderer(),
            )
            self.assertTrue(Path(result["video_path"]).is_file())
            attribution = json.loads(Path(result["attribution_path"]).read_text(encoding="utf-8"))
            self.assertEqual(len(attribution), 5)
            self.assertTrue(all("attribution" in item for item in attribution))

    def test_original_music_is_created_locally(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "original.wav"
            create_original_music(path, duration_seconds=20)
            self.assertTrue(path.is_file())
            self.assertGreater(path.stat().st_size, 1000)


if __name__ == "__main__":
    unittest.main()
