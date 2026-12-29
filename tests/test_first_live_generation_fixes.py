import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from workers.generators.gemini_client import (
    GeminiCallBudget,
    GeminiClient,
    GeminiPermanentError,
)
from workers.generators.instagram_reels_generator import (
    BRAND_BACKGROUND_HEX,
    GENERAL_FALLBACK_QUERIES,
    WEATHER_FALLBACK_QUERIES,
    InstagramReelsGenerator,
    WikimediaError,
    WikimediaVideoCandidate,
    download_wikimedia_only_scene_videos,
    generate_brand_gradient_background,
)
from workers.trends.radar import RadarTopic


OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 29, 7, 15, tzinfo=ZoneInfo("Asia/Amman"))

# Exact 12 columns returned by claim_studio_publish_job (no `attempts` column).
CLAIMED_JOB_COLUMNS = frozenset({
    "job_id",
    "owner_user_id",
    "platform",
    "target_key",
    "payload",
    "media_asset_id",
    "draft_id",
    "approval_id",
    "execution_mode",
    "scheduled_for",
    "idempotency_key",
    "fencing_token",
})


def _make_claimed_job(*, job_id: str, platform: str, target_key: str) -> dict:
    job = {
        "job_id": job_id,
        "owner_user_id": OWNER,
        "platform": platform,
        "target_key": target_key,
        "payload": {},
        "media_asset_id": None,
        "draft_id": None,
        "approval_id": None,
        "execution_mode": "dry_run",
        "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
        "idempotency_key": f"idem-{job_id}",
        "fencing_token": 1,
    }
    assert set(job.keys()) == CLAIMED_JOB_COLUMNS
    return job


def _make_candidate(tag: str) -> WikimediaVideoCandidate:
    return WikimediaVideoCandidate(
        title=f"File:{tag}.webm",
        source_page_url=f"https://commons.wikimedia.org/wiki/File:{tag}.webm",
        download_url=f"https://upload.wikimedia.org/wikipedia/commons/a/ab/{tag}.webm",
        mime_type="video/webm",
        size_bytes=256000,
        license_short_name="CC BY 4.0",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        artist="Jordan Contributor",
        credit="Own work",
        description=f"Clip for {tag}",
    )


class FakeBudgetRepository:
    def __init__(self, jobs=None):
        self.jobs = list(jobs or [])
        self.drafts = []
        self.history = []

    def list_publish_jobs(self, owner_user_id: str, limit: int = 500):
        return [dict(row) for row in self.jobs][:limit]

    def list_drafts(self, owner_user_id: str):
        return [dict(row) for row in self.drafts]

    def list_content_history(self, owner_user_id: str, limit: int = 500):
        return [dict(row) for row in self.history][:limit]

    def save_draft(self, owner_user_id: str, draft: dict):
        self.drafts.append(dict(draft))
        return dict(draft)

    def upload_media_asset(self, owner_user_id: str, local_path, *, original_filename="generated-reel.mp4", duration_sec, width, height):
        import uuid
        asset_id = str(uuid.uuid4())
        return {
            "id": asset_id,
            "asset_id": asset_id,
            "owner_user_id": owner_user_id,
            "storage_path": f"{owner_user_id}/{asset_id}.mp4",
            "original_filename": original_filename,
            "media_type": "video",
            "mime_type": "video/mp4",
            "size_bytes": Path(local_path).stat().st_size,
            "status": "ready",
            "metadata": {"properties": {"width": int(width), "height": int(height), "duration_sec": float(duration_sec)}},
        }

    def delete_media_asset(self, owner_user_id: str, asset_id: str, *, storage_path=None):
        return None


class FakeGeminiResponse:
    def __init__(self, payload: dict):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return {
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": json.dumps(self._payload, ensure_ascii=False)}]},
            }]
        }


class FakeGeminiSession:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeGeminiResponse(self.payload)


class FakeTrendRadar:
    def __init__(self, topics):
        self.topics = list(topics)

    def fetch_topics(self):
        return list(self.topics)


class FakeVoiceGenerator:
    def generate(self, narration, output_path):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"fake-audio" * 50)
        return str(output_path)


class FakeRenderer:
    def render(self, *, workdir, scenes, clip_paths, voiceover_path, music_path, output_path):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 160_000)
        return {
            "duration_sec": 25.0,
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
            "audio_codec": "aac",
            "size_bytes": Path(output_path).stat().st_size,
        }


def _fake_bg_generator(destination, *, duration_seconds=8.0, width=1080, height=1920):
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"fake-gradient-mp4" * 200)
    return str(target)


class ClaimedJobAttemptsBudgetTests(unittest.TestCase):
    def test_budget_accepts_claimed_facebook_job_with_exact_12_columns_and_durable_attempts_1(self):
        claimed = _make_claimed_job(
            job_id="fb-claim-001",
            platform="facebook",
            target_key="facebook_news_generate",
        )
        durable_rows = [{
            "id": "fb-claim-001",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }]
        budget = GeminiCallBudget(FakeBudgetRepository(durable_rows), now=NOW)

        budget.reserve_call(OWNER, claimed)

        with self.assertRaises(GeminiPermanentError) as caught:
            budget.reserve_call(OWNER, claimed)
        self.assertEqual(caught.exception.error_code, "gemini_duplicate_call_for_attempt")

    def test_budget_accepts_claimed_instagram_job_with_exact_12_columns_up_to_3_calls(self):
        claimed = _make_claimed_job(
            job_id="ig-claim-001",
            platform="instagram",
            target_key="instagram_reels_generate",
        )
        durable_rows = [{
            "id": "ig-claim-001",
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_generate",
            "attempts": 1,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }]
        budget = GeminiCallBudget(FakeBudgetRepository(durable_rows), now=NOW)

        budget.reserve_call(OWNER, claimed)
        budget.reserve_call(OWNER, claimed)
        budget.reserve_call(OWNER, claimed)

        with self.assertRaises(GeminiPermanentError) as caught:
            budget.reserve_call(OWNER, claimed)
        self.assertEqual(caught.exception.error_code, "gemini_duplicate_call_for_attempt")

    def test_budget_still_rejects_when_attempts_less_than_1_in_both_claimed_and_durable_row(self):
        claimed = _make_claimed_job(
            job_id="fb-claim-zero",
            platform="facebook",
            target_key="facebook_news_generate",
        )
        durable_zero = [{
            "id": "fb-claim-zero",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 0,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }]
        with self.assertRaises(GeminiPermanentError) as caught:
            GeminiCallBudget(FakeBudgetRepository(durable_zero), now=NOW).reserve_call(OWNER, claimed)
        self.assertEqual(caught.exception.error_code, "gemini_budget_job_invalid")

        with self.assertRaises(GeminiPermanentError) as caught_missing:
            GeminiCallBudget(FakeBudgetRepository([]), now=NOW).reserve_call(OWNER, claimed)
        self.assertEqual(caught_missing.exception.error_code, "gemini_budget_job_invalid")

        with self.assertRaises(GeminiPermanentError) as caught_explicit_zero:
            GeminiCallBudget(FakeBudgetRepository(durable_zero), now=NOW).reserve_call(
                OWNER, {**claimed, "attempts": 0}
            )
        self.assertEqual(caught_explicit_zero.exception.error_code, "gemini_budget_job_invalid")


class WikimediaFallbackAndReportingTests(unittest.TestCase):
    def test_fallback_chain_covers_original_first_two_words_weather_generic_and_ffmpeg_gradient(self):
        searched: list[str] = []

        class SelectiveWikimediaClient:
            def search_videos(self, query, limit=10):
                searched.append(query)
                if query == "amman skyline sunset":
                    return [_make_candidate("orig_1")]
                if query == "cold front":
                    return [_make_candidate("two_words_2")]
                if query == "rain clouds":
                    return [_make_candidate("weather_generic_3")]
                if query.startswith("broken error"):
                    raise WikimediaError("wikimedia_http_5xx", retryable=True)
                return []

            def download_video(self, candidate, destination):
                Path(destination).parent.mkdir(parents=True, exist_ok=True)
                Path(destination).write_bytes(b"fake-webm-bytes")
                return str(destination)

        scenes = [
            {"heading": "أ", "body": "ب", "search_query": "amman skyline sunset"},
            {"heading": "أ", "body": "ب", "search_query": "cold front storm jordan"},
            {"heading": "أ", "body": "ب", "search_query": "rare mountain fog winter"},
            {"heading": "أ", "body": "ب", "search_query": "nonexistent clip query"},
            {"heading": "أ", "body": "ب", "search_query": "broken error scene query"},
        ]
        # Pre-seed used_download_urls with weather_generic_3 after scene 3 so scene 4 & 5 exhaust weather generics
        with tempfile.TemporaryDirectory() as tmpdir:
            assets = download_wikimedia_only_scene_videos(
                scenes,
                tmpdir,
                SelectiveWikimediaClient(),
                topic_kind="trend_weather",
                background_generator=_fake_bg_generator,
            )

        self.assertEqual(len(assets), 5)
        self.assertEqual(assets[0].fallback_type, "original")
        self.assertEqual(assets[1].fallback_type, "first_two_words")
        self.assertEqual(assets[1].matched_query, "cold front")
        self.assertEqual(assets[2].fallback_type, "generic_query")
        self.assertEqual(assets[2].matched_query, "rain clouds")
        self.assertEqual(assets[3].fallback_type, "ffmpeg_gradient")
        self.assertEqual(assets[3].matched_query, f"color:{BRAND_BACKGROUND_HEX}")
        self.assertEqual(assets[4].fallback_type, "ffmpeg_gradient")
        for weather_q in WEATHER_FALLBACK_QUERIES:
            self.assertIn(weather_q, searched)
        for general_q in GENERAL_FALLBACK_QUERIES:
            self.assertNotIn(general_q, searched)

    def test_general_topic_uses_general_fallback_queries_not_weather(self):
        searched: list[str] = []

        class EmptyWikimediaClient:
            def search_videos(self, query, limit=10):
                searched.append(query)
                if query == "office work":
                    return [_make_candidate("office_1")]
                return []

            def download_video(self, candidate, destination):
                Path(destination).parent.mkdir(parents=True, exist_ok=True)
                Path(destination).write_bytes(b"fake-webm-bytes")
                return str(destination)

        scenes = [
            {"heading": "أ", "body": "ب", "search_query": f"specific topic clip {i}"}
            for i in range(1, 6)
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            assets = download_wikimedia_only_scene_videos(
                scenes,
                tmpdir,
                EmptyWikimediaClient(),
                topic_kind="trend_news",
                background_generator=_fake_bg_generator,
            )

        self.assertEqual(len(assets), 5)
        self.assertEqual(assets[0].fallback_type, "generic_query")
        self.assertEqual(assets[0].matched_query, "office work")
        self.assertTrue(all(a.fallback_type == "ffmpeg_gradient" for a in assets[1:]))
        for general_q in GENERAL_FALLBACK_QUERIES:
            self.assertIn(general_q, searched)
        for weather_q in WEATHER_FALLBACK_QUERIES:
            self.assertNotIn(weather_q, searched)

    def test_generate_brand_gradient_background_invokes_ffmpeg_with_brand_color_0D1524(self):
        captured: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            captured.append(list(cmd))
            out_path = Path(cmd[-1])
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"fake-h264-gradient" * 50)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "bg.mp4"
            with mock.patch("workers.generators.instagram_reels_generator.shutil.which", return_value="/usr/bin/ffmpeg"):
                with mock.patch("workers.generators.instagram_reels_generator.subprocess.run", side_effect=fake_run):
                    result_path = generate_brand_gradient_background(out, duration_seconds=6.5)

            self.assertEqual(Path(result_path), out)
            self.assertTrue(out.is_file())
            self.assertEqual(len(captured), 1)
            cmd_str = " ".join(captured[0])
            self.assertIn(f"0x{BRAND_BACKGROUND_HEX}", cmd_str)
            self.assertIn("geq=", cmd_str)
            self.assertIn("scale=1080:1920", cmd_str)
            self.assertIn("6.500", cmd_str)

    def test_generate_brand_gradient_background_creates_real_vertical_mp4(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe unavailable")
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "bg.mp4"
            result_path = generate_brand_gradient_background(out, duration_seconds=1.5)
            self.assertEqual(Path(result_path), out)
            self.assertTrue(out.is_file())
            self.assertGreater(out.stat().st_size, 1000)
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-show_entries", "stream=codec_name,width,height",
                    "-of", "json", str(out),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            streams = json.loads(probe.stdout)["streams"]
            self.assertEqual(streams[0]["codec_name"], "h264")
            self.assertEqual(int(streams[0]["width"]), 1080)
            self.assertEqual(int(streams[0]["height"]), 1920)

    def test_instagram_handle_with_claimed_job_no_attempts_records_fallbacks_and_script_source(self):
        claimed = _make_claimed_job(
            job_id="ig-claim-live-002",
            platform="instagram",
            target_key="instagram_reels_generate",
        )
        claimed["_schedule_rows"] = [{
            "id": "sched-ig-live",
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_publish",
            "enabled": True,
            "execution_mode": "live",
            "require_approval": True,
            "timezone": "Asia/Amman",
            "schedule_slots": [
                {"local_time": "12:00", "weekdays": list(range(7))},
                {"local_time": "17:00", "weekdays": list(range(7))},
                {"local_time": "21:00", "weekdays": list(range(7))},
            ],
        }]
        durable_rows = [{
            "id": "ig-claim-live-002",
            "owner_user_id": OWNER,
            "target_key": "instagram_reels_generate",
            "attempts": 2,
            "updated_at": NOW.astimezone(timezone.utc).isoformat(),
        }]
        repo = FakeBudgetRepository(durable_rows)
        budget = GeminiCallBudget(repo, now=NOW)
        trend_script_payload = {
            "topic": "كتلة هوائية باردة في الأردن",
            "tone": "funny",
            "hook": "كتلة هوائية جديدة جاية علينا",
            "closing_question": "طلّعتوا الصوبات ولا لسا؟",
            "narration": (
                "كتلة هوائية جديدة جاية علينا والجو صار بده صوبة وشاي. "
                "الأرصاد حذرت من انخفاض واضح على درجات الحرارة وأمطار غزيرة في أغلب المناطق. "
                "يعني اللي كان مفكر يغسل سيارته اليوم يأجلها لبعدين أحسن. "
                "المهم ننتبه على الطرق ونبعد عن مجاري السيول ونتابع النشرات الرسمية أول بأول. "
                "طلّعتوا الصوبات ولا لسا؟"
            ),
            "caption": "الأرصاد تحذر من كتلة هوائية باردة وأمطار غزيرة.\n\nطلّعتوا الصوبات ولا لسا؟\n\nالمصدر: قناة المملكة",
            "hashtags": ["كتلة_هوائية", "الأردن", "الطقس"],
            "scenes": [
                {"heading": "كتلة هوائية جديدة جاية علينا", "body": "الأرصاد تتوقع انخفاضاً واضحاً في درجات الحرارة.", "search_query": "rainy amman street"},
                {"heading": "أمطار غزيرة مرتقبة", "body": "هطول أمطار متوقعة في معظم المحافظات.", "search_query": "heavy rain clouds sky"},
                {"heading": "تحذيرات للسلامة", "body": "الدفاع المدني يدعو للابتعاد عن مجاري السيول.", "search_query": "unknown mountain road storm"},
                {"heading": "الصوبة والشاي جاهزين", "body": "أجواء شتوية بامتياز خلال الساعات القادمة.", "search_query": "unmatched clip query"},
                {"heading": "خليك متابع النشرة", "body": "متابعة التحديثات الرسمية ضرورية اليوم.", "search_query": "another unmatched query"},
            ],
        }
        gemini_client = GeminiClient(
            api_key="test-key",
            model="gemini-2.5-flash",
            session=FakeGeminiSession(trend_script_payload),
            budget=budget,
        )
        topic = RadarTopic(
            topic_id="weather000000001",
            query="كتلة هوائية",
            score=12000,
            approx_traffic=10000,
            kind="weather",
            evidence=({
                "title": "الأرصاد تحذر من كتلة هوائية باردة",
                "snippet": "انخفاض واضح على درجات الحرارة وأمطار غزيرة وتحذيرات من مجاري السيول.",
                "url": "https://www.almamlakatv.com/news/cold-front",
                "source": "قناة المملكة",
            },),
            sensitive=False,
        )

        class PartialWikimediaClient:
            def __init__(self):
                self._n = 0

            def search_videos(self, query, limit=10):
                self._n += 1
                if query == "rainy amman street":
                    return [_make_candidate(f"orig_{self._n}")]
                if query == "heavy rain":
                    return [_make_candidate(f"two_{self._n}")]
                if query == "snow city":
                    return [_make_candidate("snow_city_only")]
                return []

            def download_video(self, candidate, destination):
                Path(destination).parent.mkdir(parents=True, exist_ok=True)
                Path(destination).write_bytes(b"fake-webm")
                return str(destination)

        with tempfile.TemporaryDirectory() as tmpdir:
            generator = InstagramReelsGenerator(
                repository=repo,
                wikimedia_client=PartialWikimediaClient(),
                voice_generator=FakeVoiceGenerator(),
                renderer=FakeRenderer(),
                workdir_root=tmpdir,
                gemini_client=gemini_client,
                trend_radar=FakeTrendRadar([topic]),
            )
            with mock.patch(
                "workers.generators.instagram_reels_generator.generate_brand_gradient_background",
                side_effect=_fake_bg_generator,
            ):
                result = generator.handle(OWNER, claimed)

            self.assertEqual(result["generated_count"], 3)
            self.assertEqual(result["trend_script_count"], 1)
            self.assertEqual(len(result["artifacts"]), 3)

            # Verify durable attempt=2 was resolved for the workdir path
            self.assertIn("attempt-2", result["artifacts"][0]["workdir"])

            # Reel 1: from radar, with fallbacks recorded
            reel1 = result["artifacts"][0]
            self.assertEqual(reel1["script_source"], "radar")
            self.assertEqual(reel1["fallback_scene_count"], 4)
            self.assertIn("first_two_words", reel1["fallback_types"])
            self.assertIn("generic_query", reel1["fallback_types"])
            self.assertIn("ffmpeg_gradient", reel1["fallback_types"])
            self.assertEqual(len(reel1["scene_fallbacks"]), 5)

            # Reels 2 and 3: from offline_bank, all 5 scenes used ffmpeg_gradient
            for reel in result["artifacts"][1:]:
                self.assertEqual(reel["script_source"], "offline_bank")
                self.assertEqual(reel["fallback_scene_count"], 5)
                self.assertEqual(reel["fallback_types"], ["ffmpeg_gradient"])

            # Verify manifest.json mirrors the reporting fields
            manifest = json.loads(Path(reel1["manifest_path"]).read_text(encoding="utf-8"))
            self.assertEqual(manifest["script_source"], "radar")
            self.assertEqual(manifest["fallback_scene_count"], 4)
            self.assertEqual(manifest["fallback_types"], reel1["fallback_types"])


if __name__ == "__main__":
    unittest.main()
