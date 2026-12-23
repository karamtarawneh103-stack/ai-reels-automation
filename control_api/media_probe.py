"""Measure an uploaded media file on the server: duration and display dimensions.

The file stays in private storage. Only the parts that hold the measurements are
read, through HTTP range requests: an image's first bytes, or a video's ``moov``
box wherever it sits in the file. Nothing here trusts values sent by the browser.
"""
from __future__ import annotations

import io
from typing import Any, Awaitable, Callable, Mapping

import httpx
from PIL import Image

from .live_publish import _parse_mp4_mov_metadata

FIRST_READ_BYTES = 64 * 1024
IMAGE_HEAD_BYTES = 512 * 1024
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_MOOV_BYTES = 8 * 1024 * 1024
MAX_TOP_LEVEL_BOXES = 64
VIDEO_MIME_TYPES = frozenset({"video/mp4", "video/quicktime"})
IMAGE_MIME_TYPES = frozenset({"image/jpeg", "image/png"})

FetchRange = Callable[[int, int], Awaitable[bytes]]


class MediaProbeError(Exception):
    """The file could not be measured; the upload itself is not affected."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _properties(width: int, height: int, duration_sec: float | None) -> dict[str, Any]:
    if width <= 0 or height <= 0:
        raise MediaProbeError("invalid_dimensions")
    return {
        "width": int(width),
        "height": int(height),
        "duration_sec": None if duration_sec is None else round(float(duration_sec), 3),
    }


async def _probe_video(fetch: FetchRange, size_bytes: int) -> dict[str, Any]:
    """Walk the top-level boxes to the ``moov`` box and read only that box."""
    buffer_start = 0
    buffer = await fetch(0, min(size_bytes, FIRST_READ_BYTES) - 1)
    offset = 0
    for _ in range(MAX_TOP_LEVEL_BOXES):
        if offset >= size_bytes:
            break
        if not buffer_start <= offset <= buffer_start + len(buffer) - 16:
            buffer_start = offset
            buffer = await fetch(offset, min(size_bytes, offset + 16) - 1)
        header = buffer[offset - buffer_start:offset - buffer_start + 16]
        if len(header) < 8:
            raise MediaProbeError("truncated_box_header")
        size32 = int.from_bytes(header[0:4], "big")
        kind = header[4:8]
        if size32 == 1:
            if len(header) < 16:
                raise MediaProbeError("truncated_box_header")
            box_size = int.from_bytes(header[8:16], "big")
            minimum = 16
        elif size32 == 0:
            box_size = size_bytes - offset
            minimum = 8
        else:
            box_size = size32
            minimum = 8
        if box_size < minimum or offset + box_size > size_bytes:
            raise MediaProbeError("invalid_box_size")
        if kind == b"moov":
            if box_size > MAX_MOOV_BYTES:
                raise MediaProbeError("moov_too_large")
            end = offset + box_size
            if buffer_start <= offset and end <= buffer_start + len(buffer):
                moov = buffer[offset - buffer_start:end - buffer_start]
            else:
                moov = await fetch(offset, end - 1)
            if len(moov) != box_size:
                raise MediaProbeError("short_read")
            try:
                parsed = _parse_mp4_mov_metadata(moov)
            except ValueError as exc:
                raise MediaProbeError(str(exc) or "unreadable_video") from None
            return _properties(int(parsed["width"]), int(parsed["height"]), float(parsed["duration_sec"]))
        offset += box_size
    raise MediaProbeError("missing_moov")


def _image_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        # EXIF orientations 5-8 display the image rotated by a quarter turn.
        if image.getexif().get(0x0112) in (5, 6, 7, 8):
            width, height = height, width
    return width, height


async def _probe_image(fetch: FetchRange, size_bytes: int) -> dict[str, Any]:
    head = await fetch(0, min(size_bytes, IMAGE_HEAD_BYTES) - 1)
    try:
        width, height = _image_size(head)
    except Exception:
        if size_bytes <= len(head) or size_bytes > MAX_IMAGE_BYTES:
            raise MediaProbeError("unreadable_image") from None
        try:
            width, height = _image_size(await fetch(0, size_bytes - 1))
        except Exception:
            raise MediaProbeError("unreadable_image") from None
    return _properties(width, height, None)


async def probe_media(fetch: FetchRange, mime_type: str, size_bytes: int) -> dict[str, Any]:
    """Return ``{"width", "height", "duration_sec"}`` measured from the file itself."""
    if not isinstance(size_bytes, int) or size_bytes <= 0:
        raise MediaProbeError("empty_file")
    if mime_type in VIDEO_MIME_TYPES:
        return await _probe_video(fetch, size_bytes)
    if mime_type in IMAGE_MIME_TYPES:
        return await _probe_image(fetch, size_bytes)
    raise MediaProbeError("unsupported_type")


async def probe_signed_url(
    url: str, mime_type: str, size_bytes: int, *, client: httpx.AsyncClient | None = None
) -> dict[str, Any]:
    """Measure a stored object through its short-lived signed URL."""
    owned = client is None
    http = client or httpx.AsyncClient(timeout=20.0, follow_redirects=False)

    async def fetch(start: int, end: int) -> bytes:
        response = await http.get(url, headers={"Range": f"bytes={start}-{end}"})
        if response.status_code != 206 or len(response.content) != end - start + 1:
            raise MediaProbeError("range_read_failed")
        return response.content

    try:
        return await probe_media(fetch, mime_type, size_bytes)
    except httpx.HTTPError:
        raise MediaProbeError("storage_unreachable") from None
    finally:
        if owned:
            await http.aclose()


def public_properties(metadata: object) -> dict[str, Any]:
    """The measured values stored on an asset, shaped as the editor reads them."""
    stored = metadata.get("properties") if isinstance(metadata, Mapping) else None
    empty = {"width": None, "height": None, "duration_sec": None, "aspect_ratio": None}
    if not isinstance(stored, Mapping):
        return empty
    width, height, duration = stored.get("width"), stored.get("height"), stored.get("duration_sec")
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        return empty
    return {
        "width": width,
        "height": height,
        "duration_sec": round(float(duration), 2) if isinstance(duration, (int, float)) and duration > 0 else None,
        "aspect_ratio": round(width / height, 3),
    }
