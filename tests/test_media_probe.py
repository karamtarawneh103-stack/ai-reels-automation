"""Media files are measured on the server, reading only the parts that hold the measurements."""
from __future__ import annotations

import asyncio
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException, Response
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_live_publish import _mp4_box, _synthetic_mp4  # noqa: E402
from test_studio_media import make_query, make_remote_response  # noqa: E402

from control_api import main as api_main  # noqa: E402
from control_api.media_probe import MediaProbeError, probe_media, public_properties  # noqa: E402
from control_api.studio_models import StudioPostPayload  # noqa: E402

OWNER = "00000000-0000-4000-8000-000000000001"
ASSET = "11111111-1111-4111-8111-111111111111"


def reader(data: bytes):
    calls: list[tuple[int, int]] = []

    async def fetch(start: int, end: int) -> bytes:
        calls.append((start, end))
        return data[start:end + 1]

    return fetch, calls


def probe(data: bytes, mime: str):
    fetch, calls = reader(data)
    return asyncio.run(probe_media(fetch, mime, len(data))), calls


def moov_last(video: bytes, padding: int) -> bytes:
    """Rebuild a synthetic file as ftyp + a large mdat + moov (the layout cameras write)."""
    boxes, offset = {}, 0
    while offset < len(video):
        size = int.from_bytes(video[offset:offset + 4], "big")
        boxes[video[offset + 4:offset + 8]] = video[offset:offset + size]
        offset += size
    return boxes[b"ftyp"] + _mp4_box(b"mdat", b"\0" * padding) + boxes[b"moov"]


def image_bytes(fmt: str, size=(1080, 1350), exif_orientation=None) -> bytes:
    out = io.BytesIO()
    image = Image.new("RGB", size, (200, 120, 40))
    if exif_orientation:
        exif = Image.Exif()
        exif[0x0112] = exif_orientation
        image.save(out, fmt, exif=exif)
    else:
        image.save(out, fmt)
    return out.getvalue()


class ProbeTests(unittest.TestCase):
    def test_vertical_video_is_measured_from_its_moov_box(self):
        measured, calls = probe(_synthetic_mp4(1080, 1920, 15), "video/mp4")
        self.assertEqual(measured, {"width": 1080, "height": 1920, "duration_sec": 15.0})
        self.assertEqual(len(calls), 1, "a small file is read once")

    def test_moov_at_the_end_of_a_large_file_is_found_without_reading_the_video_data(self):
        data = moov_last(_synthetic_mp4(1920, 1080, 42), 5 * 1024 * 1024)
        measured, calls = probe(data, "video/quicktime")
        self.assertEqual(measured, {"width": 1920, "height": 1080, "duration_sec": 42.0})
        self.assertLess(sum(end - start + 1 for start, end in calls), 80 * 1024, "the 5 MB of video data are skipped")
        self.assertLessEqual(len(calls), 3)

    def test_rotated_phone_video_reports_the_displayed_dimensions(self):
        measured, _ = probe(_synthetic_mp4(1920, 1080, 10, rotation=90), "video/mp4")
        self.assertEqual((measured["width"], measured["height"]), (1080, 1920))

    def test_images_report_dimensions_and_no_duration(self):
        self.assertEqual(probe(image_bytes("PNG"), "image/png")[0], {"width": 1080, "height": 1350, "duration_sec": None})
        self.assertEqual(probe(image_bytes("JPEG", (1200, 628)), "image/jpeg")[0]["width"], 1200)
        turned = probe(image_bytes("JPEG", (1600, 900), exif_orientation=6), "image/jpeg")[0]
        self.assertEqual((turned["width"], turned["height"]), (900, 1600))

    def test_unreadable_files_raise_a_probe_error_only(self):
        for data, mime, code in (
            (b"\0\0\0\x18ftypisom" + b"\0" * 12, "video/mp4", "missing_moov"),
            (b"\0\0\0\x18ftypisom" + b"\0" * 12 + b"junk", "video/mp4", "truncated_box_header"),
            (b"\xff\xff\xff\xffmoov" + b"\0" * 64, "video/mp4", "invalid_box_size"),
            (b"not an image at all", "image/png", "unreadable_image"),
            (b"abc", "application/pdf", "unsupported_type"),
        ):
            with self.subTest(code=code):
                fetch, _ = reader(data)
                with self.assertRaises(MediaProbeError) as raised:
                    asyncio.run(probe_media(fetch, mime, len(data)))
                self.assertEqual(raised.exception.code, code)
        fetch, _ = reader(b"")
        with self.assertRaises(MediaProbeError):
            asyncio.run(probe_media(fetch, "video/mp4", 0))

    def test_public_properties_round_like_the_editor_and_ignore_bad_data(self):
        self.assertEqual(
            public_properties({"properties": {"width": 1080, "height": 1920, "duration_sec": 15.4567}}),
            {"width": 1080, "height": 1920, "duration_sec": 15.46, "aspect_ratio": 0.562},
        )
        empty = {"width": None, "height": None, "duration_sec": None, "aspect_ratio": None}
        for bad in (None, {}, {"properties": "x"}, {"properties": {"width": 0, "height": 5}}, {"properties": {"width": "10", "height": 5}}):
            self.assertEqual(public_properties(bad), empty)


class SignedUrlProbeTests(unittest.TestCase):
    def run_probe(self, data: bytes, mime: str, *, honour_ranges: bool = True):
        import httpx
        from control_api.media_probe import probe_signed_url
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers["range"])
            if not honour_ranges:
                return httpx.Response(200, content=data)
            start, end = (int(part) for part in request.headers["range"].removeprefix("bytes=").split("-"))
            return httpx.Response(206, content=data[start:end + 1],
                                  headers={"content-range": f"bytes {start}-{end}/{len(data)}"})

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await probe_signed_url("https://storage.example/signed?token=x", mime, len(data), client=client)

        return asyncio.run(go()), seen

    def test_a_stored_video_is_measured_through_range_requests(self):
        data = moov_last(_synthetic_mp4(1080, 1920, 30), 2 * 1024 * 1024)
        measured, seen = self.run_probe(data, "video/mp4")
        self.assertEqual(measured, {"width": 1080, "height": 1920, "duration_sec": 30.0})
        self.assertEqual(seen[0], "bytes=0-65535")
        self.assertLessEqual(len(seen), 3)

    def test_storage_that_ignores_ranges_is_not_read_whole(self):
        with self.assertRaises(MediaProbeError) as raised:
            self.run_probe(_synthetic_mp4(1080, 1920, 30), "video/mp4", honour_ranges=False)
        self.assertEqual(raised.exception.code, "range_read_failed")


def context_with(table_query, storage=None):
    supabase = MagicMock()
    supabase.table.return_value = table_query
    if storage is not None:
        supabase.storage.from_.return_value = storage
    return (SimpleNamespace(id=OWNER), supabase)


class EndpointTests(unittest.TestCase):
    def test_upload_completion_stores_and_returns_the_measurements(self):
        video = _synthetic_mp4(1080, 1920, 20)
        asset = {"id": ASSET, "storage_path": f"{OWNER}/a.mp4", "mime_type": "video/mp4", "size_bytes": len(video),
                 "media_type": "video", "status": "upload_pending", "metadata": {"kept": True}}
        lookup = make_query(execute_return=SimpleNamespace(data=[asset]))
        update = make_query(execute_return=SimpleNamespace(data=[{"id": ASSET}]))
        supabase = MagicMock()
        supabase.table.side_effect = [lookup, update]
        supabase.storage.from_.return_value.create_signed_url.return_value = {"signedURL": "https://storage.example/signed"}
        remote = make_remote_response(headers={"content-range": f"bytes 0-31/{len(video)}"}, body=video[:32])
        measured = {"width": 1080, "height": 1920, "duration_sec": 20.0}
        with patch.object(api_main.httpx, "AsyncClient", return_value=remote), \
             patch.object(api_main, "probe_signed_url", new=AsyncMock(return_value=measured)) as probe_mock:
            result = asyncio.run(api_main.complete_studio_media_upload(ASSET, Response(), (SimpleNamespace(id=OWNER), supabase)))
        self.assertEqual(probe_mock.await_args.args[1:], ("video/mp4", len(video)))
        self.assertEqual(update.update.call_args.args[0]["metadata"], {"kept": True, "properties": measured})
        self.assertEqual(update.update.call_args.args[0]["status"], "ready")
        self.assertEqual((result["width"], result["height"], result["duration_sec"], result["aspect_ratio"]), (1080, 1920, 20.0, 0.562))

    def test_library_lists_measurements_without_exposing_metadata(self):
        rows = [
            {"id": ASSET, "original_filename": "a.mp4", "media_type": "video", "mime_type": "video/mp4", "size_bytes": 9,
             "status": "ready", "created_at": "2026-12-23T00:00:00+00:00",
             "metadata": {"properties": {"width": 1080, "height": 1920, "duration_sec": 12.0}, "internal": "x"}},
            {"id": "2", "original_filename": "old.jpg", "media_type": "image", "mime_type": "image/jpeg", "size_bytes": 5,
             "status": "ready", "created_at": "2026-12-22T00:00:00+00:00", "metadata": {}},
        ]
        items = api_main.list_studio_media(context_with(make_query(execute_return=SimpleNamespace(data=rows))))["items"]
        self.assertNotIn("metadata", items[0])
        self.assertEqual((items[0]["duration_sec"], items[0]["aspect_ratio"]), (12.0, 0.562))
        self.assertEqual((items[1]["width"], items[1]["aspect_ratio"]), (None, None))

    def test_older_files_are_measured_once_on_request(self):
        asset = {"id": ASSET, "storage_path": f"{OWNER}/a.jpg", "mime_type": "image/jpeg", "size_bytes": 2048, "metadata": {}}
        lookup = make_query(execute_return=SimpleNamespace(data=[asset]))
        update = make_query(execute_return=SimpleNamespace(data=[{"id": ASSET}]))
        supabase = MagicMock()
        supabase.table.side_effect = [lookup, update]
        supabase.storage.from_.return_value.create_signed_url.return_value = {"signedURL": "https://storage.example/signed"}
        measured = {"width": 1080, "height": 1350, "duration_sec": None}
        with patch.object(api_main, "probe_signed_url", new=AsyncMock(return_value=measured)):
            result = asyncio.run(api_main.measure_studio_media(ASSET, Response(), (SimpleNamespace(id=OWNER), supabase)))
        self.assertEqual(result, {"asset_id": ASSET, "width": 1080, "height": 1350, "duration_sec": None, "aspect_ratio": 0.8})
        self.assertEqual(update.update.call_args.args[0]["metadata"], {"properties": measured})

        already = {**asset, "metadata": {"properties": measured}}
        with patch.object(api_main, "probe_signed_url", new=AsyncMock(side_effect=AssertionError("measured twice"))):
            again = asyncio.run(api_main.measure_studio_media(
                ASSET, Response(), context_with(make_query(execute_return=SimpleNamespace(data=[already])))))
        self.assertEqual(again["aspect_ratio"], 0.8)

    def test_unmeasurable_or_missing_files_answer_clearly(self):
        asset = {"id": ASSET, "storage_path": f"{OWNER}/a.mp4", "mime_type": "video/mp4", "size_bytes": 99, "metadata": {}}
        supabase = MagicMock()
        supabase.table.return_value = make_query(execute_return=SimpleNamespace(data=[asset]))
        supabase.storage.from_.return_value.create_signed_url.return_value = {"signedURL": "https://storage.example/signed"}
        with patch.object(api_main, "probe_signed_url", new=AsyncMock(side_effect=MediaProbeError("missing_moov"))):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(api_main.measure_studio_media(ASSET, Response(), (SimpleNamespace(id=OWNER), supabase)))
        self.assertEqual(raised.exception.status_code, 422)
        supabase.table.return_value.update.assert_not_called()
        with self.assertRaises(HTTPException) as missing:
            asyncio.run(api_main.measure_studio_media(ASSET, Response(), context_with(make_query())))
        self.assertEqual(missing.exception.status_code, 404)


class DraftMediaFactsTests(unittest.TestCase):
    def payload(self, **media):
        return StudioPostPayload.model_validate({
            "master_text": "نص", "target_platforms": ["instagram"],
            "media": {"asset_id": ASSET, **media},
            "variants": {"instagram": {"caption": "نص", "post_type": "reel", "hashtags": []}},
        })

    def run_check(self, payload, asset, **kwargs):
        query = make_query(execute_return=SimpleNamespace(data=[asset] if asset else []))
        supabase = MagicMock()
        supabase.table.return_value = query
        asyncio.run(api_main._validate_studio_media_asset(supabase, OWNER, payload, **kwargs))
        return query

    def test_browser_values_are_replaced_by_the_stored_file_facts(self):
        asset = {"id": ASSET, "media_type": "video", "mime_type": "video/mp4", "size_bytes": 5242880,
                 "metadata": {"properties": {"width": 1080, "height": 1920, "duration_sec": 15.456}}}
        payload = self.payload(media_type="image", mime_type="image/png", size_mb=0.1, duration_sec=999, aspect_ratio=1.0)
        self.run_check(payload, asset, apply_measured=True)
        media = payload.media
        self.assertEqual((media.media_type.value, media.mime_type, media.size_mb, media.duration_sec, media.aspect_ratio),
                         ("video", "video/mp4", 5.0, 15.46, 0.562))

    def test_unmeasured_files_keep_what_the_editor_sent_for_duration_and_ratio(self):
        asset = {"id": ASSET, "media_type": "video", "mime_type": "video/mp4", "size_bytes": 1048576, "metadata": {}}
        payload = self.payload(media_type="video", duration_sec=12.5, aspect_ratio=0.56)
        self.run_check(payload, asset, apply_measured=True)
        self.assertEqual((payload.media.duration_sec, payload.media.aspect_ratio, payload.media.size_mb), (12.5, 0.56, 1.0))

    def test_stored_drafts_are_checked_but_never_rewritten(self):
        payload = self.payload(media_type="video", duration_sec=999, aspect_ratio=1.0)
        query = self.run_check(payload, {"id": ASSET})
        query.select.assert_called_once_with("id")
        self.assertEqual((payload.media.duration_sec, payload.media.aspect_ratio), (999, 1.0))
        with self.assertRaises(HTTPException) as missing:
            self.run_check(self.payload(), None, apply_measured=True)
        self.assertEqual(missing.exception.status_code, 422)

    def test_only_payloads_from_the_browser_apply_the_measurements(self):
        source = Path(api_main.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("apply_measured=True)"), 3)
        self.assertEqual(source.count("await _validate_studio_media_asset("), 6)


if __name__ == "__main__":
    unittest.main()
