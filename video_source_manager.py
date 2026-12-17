"""Free stock-video retrieval from Wikimedia Commons with license checks.

Only public-domain and Creative Commons licenses suitable for reuse are accepted.
Every downloaded asset is accompanied by attribution/license metadata.
"""
from __future__ import annotations

import json
import hashlib
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

logger = logging.getLogger("video_source_manager")
API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "AIReelsAutomation/1.0 (automated educational video project)"
ALLOWED_LICENSES = {
    "CC0", "CC BY 1.0", "CC BY 2.0", "CC BY 2.5", "CC BY 3.0",
    "CC BY 4.0", "Public domain",
}
VIDEO_SUFFIXES = {".mp4", ".webm", ".ogv", ".ogg", ".mov", ".mkv"}
MAX_DOWNLOAD_BYTES = 80 * 1024 * 1024
MIN_DURATION = 4.0
MAX_DURATION = 180.0


SEARCH_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you",
    "can", "will", "into", "when", "what", "why", "how", "are", "is",
    "a", "an", "of", "to", "in", "on", "by", "or", "as", "at", "be",
    "it", "its", "single", "hidden", "risk", "expose", "click",
}

CONCEPT_SEARCH_TERMS = {
    "threat": ["cybersecurity threat warning", "person receiving suspicious security message", "smartphone phishing scam alert"],
    "scam": ["smartphone phishing scam alert", "person checking suspicious text message"],
    "security": ["cybersecurity computer network", "data privacy technology", "computer password lock"],
    "private": ["data privacy technology", "computer password lock"],
    "cyber": ["cybersecurity computer network", "computer server data center"],
    "privacy": ["data privacy technology", "computer security lock"],
    "password": ["computer password security", "keyboard typing computer"],
    "click": ["computer mouse clicking", "computer user interface"],
    "ai": ["artificial intelligence computer", "robotics technology"],
    "artificial": ["artificial intelligence computer", "robotics technology"],
    "automation": ["industrial automation", "computer software workflow"],
    "workflow": ["computer software workflow", "industrial automation"],
    "data": ["data center servers", "computer data visualization"],
    "cloud": ["cloud computing servers", "data center servers"],
    "phone": ["smartphone technology", "mobile phone user interface"],
    "mobile": ["smartphone technology", "mobile phone user interface"],
    "app": ["smartphone application", "mobile phone user interface"],
    "network": ["computer network servers", "network cables technology"],
    "computer": ["computer technology", "computer coding programming"],
    "software": ["computer software programming", "software development"],
    "code": ["computer coding programming", "software development"],
    "robot": ["robotics technology", "industrial robot"],
    "business": ["modern office technology", "business team computer"],
    "link": ["phishing suspicious link cybersecurity", "person checking suspicious email", "smartphone online scam"],
    "unknown": ["phishing suspicious email", "cybersecurity warning computer"],
    "personal": ["personal data privacy cybersecurity", "identity theft online security"],
    "compromise": ["cybersecurity data breach", "hacker computer security alert"],
    "danger": ["phishing scam cybersecurity", "online fraud warning smartphone"],
    "email": ["phishing email cybersecurity", "suspicious email computer"],
}


def _clean_query(value: str) -> str:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]{1,}", value or "")
    cleaned = []
    for word in words:
        normalized = word.lower()
        if normalized in SEARCH_STOPWORDS:
            continue
        if len(word) < 3 and normalized not in {"ai", "vr", "3d"}:
            continue
        if normalized not in {item.lower() for item in cleaned}:
            cleaned.append(word)
    return " ".join(cleaned[:8])


def _scene_search_queries(scene: dict) -> list[str]:
    """Build short visual search phrases rather than searching the narration verbatim."""
    heading = _clean_query(scene.get("heading", ""))
    body = _clean_query(scene.get("body", ""))
    combined = _clean_query(f"{scene.get('heading', '')} {scene.get('body', '')}")
    queries = []
    for candidate in (heading, body, combined):
        if candidate and candidate.lower() not in {q.lower() for q in queries}:
            queries.append(candidate)

    tokens = list(dict.fromkeys(word.lower() for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]{1,}", combined)))
    for token, expansions in CONCEPT_SEARCH_TERMS.items():
        if token in tokens:
            for phrase in expansions:
                if phrase.lower() not in {q.lower() for q in queries}:
                    queries.append(phrase)

    # Broad but still topic-relevant visual fallbacks; never substitute generated still cards.
    for phrase in ("technology computer video", "digital technology video"):
        if phrase.lower() not in {q.lower() for q in queries}:
            queries.append(phrase)
    return queries[:8]


def _search_many(queries: list[str], limit: int = 12) -> list[str]:
    """Search multiple short phrases and merge Commons results without duplicates."""
    found = []
    seen = set()
    # Keep request volume low; focused searches outperform flooding Commons.
    for query_index, query in enumerate(queries[:5]):
        if query_index:
            time.sleep(1.0)
        try:
            titles = _search(query, limit=min(limit, 8))
        except WikimediaRateLimited:
            # A 429 is host-wide; do not fan out more searches against the same host.
            raise
        except requests.RequestException as exc:
            logger.warning("Wikimedia search failed for %r: %s", query, exc)
            continue
        for title in titles:
            if title not in seen:
                seen.add(title)
                found.append(title)
        if len(found) >= 30:
            break
    return found


class WikimediaRateLimited(requests.HTTPError):
    """Raised when Wikimedia asks this client to stop making requests."""

    def __init__(self, response):
        self.retry_after = response.headers.get("Retry-After")
        super().__init__(f"Wikimedia rate limit HTTP 429: {response.text[:300]}", response=response)


def _get_with_retry(url: str, *, params=None, stream=False, timeout=30, attempts=5):
    """Make polite Wikimedia requests and back off on rate limits/transient failures."""
    last_error = None
    for attempt in range(attempts):
        try:
            response = requests.get(
                url, params=params, headers={"User-Agent": USER_AGENT},
                stream=stream, timeout=timeout,
            )
            if response.status_code == 429:
                limited = WikimediaRateLimited(response)
                if attempt == 0 and attempts > 1:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = min(60.0, max(2.0, float(retry_after))) if retry_after else 15.0
                    except (TypeError, ValueError):
                        delay = 15.0
                    logger.warning(
                        "Wikimedia rate limit HTTP 429; one respectful retry in %.1fs, "
                        "then this source will be abandoned (%s/%s)",
                        delay, attempt + 1, attempts,
                    )
                    time.sleep(delay)
                    continue
                raise limited
            if response.status_code in {408, 500, 502, 503, 504}:
                retry_after = response.headers.get("Retry-After")
                try:
                    delay = min(60.0, max(2.0, float(retry_after))) if retry_after else min(30.0, 2.0 ** attempt)
                except (TypeError, ValueError):
                    delay = min(30.0, 2.0 ** attempt)
                last_error = requests.HTTPError(
                    f"{response.status_code} transient Wikimedia response", response=response
                )
                if attempt + 1 < attempts:
                    logger.warning(
                        "Wikimedia transient HTTP %s; retrying in %.1fs (%s/%s)",
                        response.status_code, delay, attempt + 1, attempts,
                    )
                    time.sleep(delay)
                    continue
            response.raise_for_status()
            return response
        except WikimediaRateLimited:
            raise
        except requests.RequestException as exc:
            last_error = exc
            if attempt + 1 >= attempts:
                break
            delay = min(30.0, 2.0 ** attempt)
            logger.warning("Wikimedia request failed; retrying in %.1fs (%s/%s): %s",
                           delay, attempt + 1, attempts, exc)
            time.sleep(delay)
    raise last_error or RuntimeError("Wikimedia request failed without a response.")


def _metadata_many(titles: list[str]) -> dict[str, dict]:
    """Fetch metadata for multiple Commons files in one API request."""
    if not titles:
        return {}
    response = _get_with_retry(
        API,
        params={
            "action": "query", "format": "json", "prop": "imageinfo",
            "iiprop": "url|size|mime|extmetadata", "titles": "|".join(titles[:50]),
        },
        timeout=30,
    )
    pages = response.json().get("query", {}).get("pages", {})
    results = {}
    for page in pages.values():
        title = page.get("title")
        info = (page.get("imageinfo") or [{}])[0]
        if not title or not info:
            continue
        ext = info.get("extmetadata") or {}

        def field(name: str) -> str:
            value = ext.get(name) or {}
            return re.sub(r"<[^>]+>", " ", str(value.get("value", ""))).strip()

        license_name = field("LicenseShortName")
        if license_name not in ALLOWED_LICENSES:
            continue
        url = info.get("url", "")
        suffix = Path(unquote(urlparse(url).path)).suffix.lower()
        if suffix not in VIDEO_SUFFIXES:
            continue
        size = int(info.get("size") or 0)
        if not url.startswith("https://") or size <= 0 or size > MAX_DOWNLOAD_BYTES:
            continue
        artist, credit = field("Artist"), field("Credit")
        if license_name.startswith("CC BY ") and not (artist or credit):
            continue
        results[title] = {
            "title": title, "url": url, "size": size, "license": license_name,
            "artist": artist, "credit": credit, "description": field("ImageDescription"),
            "source_page": "https://commons.wikimedia.org/wiki/" + title.replace(" ", "_"),
        }
    return results


def _metadata(title: str) -> dict | None:
    return _metadata_many([title]).get(title)

def _search(query: str, limit: int = 12) -> list[str]:
    response = _get_with_retry(
        API,
        params={
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": f"filetype:video {query}", "gsrnamespace": 6,
            "gsrlimit": limit,
        },
        timeout=30,
    )
    pages = response.json().get("query", {}).get("pages", {})
    return [p["title"] for p in pages.values() if p.get("title")]


def _unique_frame_hashes(output: str) -> set[str]:
    hashes = set()
    for line in (output or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(",")
        if parts:
            hashes.add(parts[-1].strip())
    return hashes


def _probe(path: Path) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe is required to validate downloaded footage.")
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type", "-of", "json", str(path)],
        check=True, capture_output=True, text=True, timeout=30,
    )
    metadata = json.loads(result.stdout)
    if not any(stream.get("codec_type") == "video"
               for stream in metadata.get("streams", [])):
        raise RuntimeError("Downloaded footage contains no video stream.")
    duration = float(metadata.get("format", {}).get("duration", 0))
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required to validate footage motion.")
    motion = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path),
         "-vf", "fps=1,scale=32:32:flags=area,format=gray",
         "-frames:v", "8", "-f", "framemd5", "-"],
        check=True, capture_output=True, text=True, timeout=90,
    )
    if len(_unique_frame_hashes(motion.stdout)) < 3:
        raise RuntimeError("Footage appears static; at least three distinct sampled frames are required.")
    return duration


def _download_commons_scene_videos(scenes: list[dict], workdir: Path) -> tuple[list[Path], list[dict]]:
    """Find distinct reusable video clips matching each scene; fail closed."""
    workdir.mkdir(parents=True, exist_ok=True)
    selected_titles: set[str] = set()
    clip_paths: list[Path] = []
    manifest: list[dict] = []

    for index, scene in enumerate(scenes, 1):
        queries = _scene_search_queries(scene)
        if not queries:
            raise RuntimeError(f"Scene {index} has no searchable English keywords.")
        logger.info("Scene %s visual search queries: %s", index, " | ".join(queries))
        titles = _search_many(queries)
        remaining_titles = [title for title in titles if title not in selected_titles]
        try:
            metadata = _metadata_many(remaining_titles)
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise RuntimeError(
                f"Could not retrieve Wikimedia metadata after rate-limit retries: {exc}"
            ) from exc
        candidates = [metadata[title] for title in remaining_titles if title in metadata]
        if not candidates:
            raise RuntimeError(
                f"No verified, reusable Wikimedia Commons video matched scene {index}; "
                f"searched phrases: {queries!r}; Commons results inspected: {len(titles)}"
            )

        last_error = None
        downloaded = None
        chosen = None
        for item in candidates[:12]:
            target = workdir / f"scene_{index:02d}{Path(urlparse(item['url']).path).suffix.lower()}"
            try:
                # A download 429 is a host-wide block. Do not retry this file or
                # hammer the same host with the remaining candidate files.
                with _get_with_retry(
                    item["url"], stream=True, timeout=(20, 90), attempts=1,
                ) as response:
                    declared = int(response.headers.get("Content-Length") or item["size"])
                    if declared > MAX_DOWNLOAD_BYTES:
                        raise RuntimeError("Video asset exceeds the configured download limit.")
                    total = 0
                    with target.open("wb") as output:
                        for chunk in response.iter_content(chunk_size=1024 * 1024):
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > MAX_DOWNLOAD_BYTES:
                                raise RuntimeError("Video asset exceeded the download limit.")
                            output.write(chunk)
                duration = _probe(target)
                if not MIN_DURATION <= duration <= MAX_DURATION:
                    raise RuntimeError(f"Clip duration {duration:.1f}s is outside accepted limits.")
                downloaded = target
                chosen = item
                chosen["duration_seconds"] = round(duration, 2)
                break
            except WikimediaRateLimited as exc:
                target.unlink(missing_ok=True)
                raise RuntimeError(
                    "Wikimedia Commons is rate-limiting video downloads (HTTP 429). "
                    "Stopped immediately to avoid repeated blocked requests. "
                    "Retry after the provider's cooldown or use an alternate licensed video source."
                ) from exc
            except Exception as exc:
                last_error = exc
                target.unlink(missing_ok=True)
                logger.warning("Rejected Commons video %s: %s", item["title"], exc)

        if downloaded is None or chosen is None:
            raise RuntimeError(
                f"Could not download and validate footage for scene {index}: {last_error}"
            )
        selected_titles.add(chosen["title"])
        clip_paths.append(downloaded)
        manifest.append({"scene": index, **chosen})
        logger.info(
            "Scene %s footage selected: %s (%s)",
            index, chosen["title"], chosen["license"],
        )

    (workdir / "footage_licenses.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return clip_paths, manifest




PIXABAY_API = "https://pixabay.com/api/videos/"
PIXABAY_LICENSE_URL = "https://pixabay.com/service/license-summary/"
PIXABAY_CACHE_TTL = 24 * 60 * 60
PIXABAY_ALLOWED_HOSTS = {"pixabay.com", "cdn.pixabay.com"}


class PixabayRateLimited(requests.HTTPError):
    """Raised when Pixabay rate-limits this client; do not retry the provider."""


def _pixabay_search(query: str, api_key: str, cache_dir: Path | None = None) -> list[dict]:
    """Search Pixabay videos, caching API responses for 24 hours."""
    cache_dir = cache_dir or Path(os.getenv("PIXABAY_CACHE_DIR", ".cache/pixabay"))
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_key = hashlib.sha256(query.strip().lower().encode("utf-8")).hexdigest()
    cache_file = cache_dir / f"{cache_key}.json"
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if time.time() - float(cached.get("cached_at", 0)) < PIXABAY_CACHE_TTL:
                hits = cached.get("hits", [])
                return hits if isinstance(hits, list) else []
        except (OSError, ValueError, TypeError):
            cache_file.unlink(missing_ok=True)

    response = requests.get(
        PIXABAY_API,
        params={"key": api_key, "q": query, "per_page": 20, "safesearch": "true"},
        headers={"User-Agent": USER_AGENT},
        timeout=30,
    )
    if response.status_code == 429:
        raise PixabayRateLimited("Pixabay API rate limit HTTP 429")
    response.raise_for_status()
    payload = response.json()
    hits = payload.get("hits", [])
    if not isinstance(hits, list):
        hits = []
    # Cache only the response data, never the API key or request URL.
    cache_file.write_text(
        json.dumps({"cached_at": time.time(), "hits": hits}, ensure_ascii=False),
        encoding="utf-8",
    )
    return hits


def _pixabay_file_candidates(video: dict) -> list[dict]:
    """Return trusted HTTPS MP4 renditions, preferring portrait and near-Reels dimensions."""
    candidates = []
    for quality in ("large", "medium", "small", "tiny"):
        item = (video.get("videos") or {}).get(quality) or {}
        url = item.get("url", "")
        parsed = urlparse(url)
        width, height = int(item.get("width") or 0), int(item.get("height") or 0)
        if (
            parsed.scheme == "https"
            and parsed.hostname in PIXABAY_ALLOWED_HOSTS
            and parsed.path.lower().endswith(".mp4")
            and width >= 640 and height >= 360
            and int(item.get("size") or 0) <= MAX_DOWNLOAD_BYTES
        ):
            candidates.append({**item, "quality": quality})
    candidates.sort(
        key=lambda item: (
            0 if (item.get("height") or 0) > (item.get("width") or 0) else 1,
            abs((item.get("width") or 0) / max(item.get("height") or 1, 1) - (9 / 16)),
            -int(item.get("size") or 0),
        )
    )
    return candidates


def _download_pixabay_scene(
    scene: dict, index: int, workdir: Path, selected_ids: set[int], api_key: str
) -> tuple[Path, dict]:
    queries = _scene_search_queries(scene)[:2]
    last_error = "No relevant Pixabay portrait video result was found."
    cache_dir = Path(os.getenv("PIXABAY_CACHE_DIR", ".cache/pixabay"))
    for query in queries:
        logger.info("Pixabay scene %s search: %s", index, query)
        hits = _pixabay_search(query, api_key, cache_dir)
        for hit in hits:
            video_id = hit.get("id")
            if not isinstance(video_id, int) or video_id in selected_ids:
                continue
            duration = float(hit.get("duration") or 0)
            if not MIN_DURATION <= duration <= MAX_DURATION:
                continue
            for file_info in _pixabay_file_candidates(hit):
                target = workdir / f"scene_{index:02d}_{video_id}.mp4"
                try:
                    response = requests.get(
                        file_info["url"], stream=True, timeout=(20, 90),
                        headers={"User-Agent": USER_AGENT},
                    )
                    if response.status_code == 429:
                        raise PixabayRateLimited("Pixabay video CDN rate limit HTTP 429")
                    response.raise_for_status()
                    declared = int(response.headers.get("Content-Length") or file_info.get("size") or 0)
                    if declared > MAX_DOWNLOAD_BYTES:
                        raise RuntimeError("Pixabay video exceeds the configured download limit.")
                    total = 0
                    with target.open("wb") as output:
                        for chunk in response.iter_content(chunk_size=1024 * 1024):
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > MAX_DOWNLOAD_BYTES:
                                raise RuntimeError("Pixabay video exceeded the configured download limit.")
                            output.write(chunk)
                    measured_duration = _probe(target)
                    if not MIN_DURATION <= measured_duration <= MAX_DURATION:
                        raise RuntimeError(
                            f"Pixabay clip duration {measured_duration:.1f}s is outside accepted limits."
                        )
                    creator = str(hit.get("user") or "Pixabay contributor")
                    source_page = hit.get("pageURL") or f"https://pixabay.com/videos/id-{video_id}/"
                    metadata = {
                        "provider": "Pixabay",
                        "title": f"Pixabay video {video_id}",
                        "video_id": video_id,
                        "url": file_info["url"],
                        "size": total,
                        "duration_seconds": round(measured_duration, 2),
                        "license": "Pixabay Content License",
                        "artist": creator,
                        "credit": f"Video by {creator} on Pixabay",
                        "description": str(hit.get("tags") or ""),
                        "source_page": source_page,
                        "license_url": PIXABAY_LICENSE_URL,
                        "width": file_info["width"],
                        "height": file_info["height"],
                    }
                    selected_ids.add(video_id)
                    logger.info("Scene %s footage selected from Pixabay: %s", index, source_page)
                    return target, metadata
                except PixabayRateLimited:
                    target.unlink(missing_ok=True)
                    raise
                except requests.HTTPError as exc:
                    target.unlink(missing_ok=True)
                    if exc.response is not None and exc.response.status_code == 429:
                        raise PixabayRateLimited("Pixabay video CDN rate limit HTTP 429") from exc
                    last_error = str(exc)
                except Exception as exc:
                    last_error = str(exc)
                    target.unlink(missing_ok=True)
                    logger.warning("Rejected Pixabay video %s: %s", video_id, exc)
    raise RuntimeError(f"Pixabay could not provide validated footage for scene {index}: {last_error}")


def _download_pixabay_scene_videos(
    scenes: list[dict], workdir: Path, api_key: str
) -> tuple[list[Path], list[dict]]:
    workdir.mkdir(parents=True, exist_ok=True)
    selected_ids: set[int] = set()
    clip_paths: list[Path] = []
    manifest: list[dict] = []
    for index, scene in enumerate(scenes, 1):
        clip, metadata = _download_pixabay_scene(scene, index, workdir, selected_ids, api_key)
        clip_paths.append(clip)
        manifest.append({"scene": index, **metadata})
    return clip_paths, manifest


PEXELS_API = "https://api.pexels.com/v1/videos/search"
PEXELS_LICENSE_URL = "https://www.pexels.com/license/"


class PexelsRateLimited(requests.HTTPError):
    """Raised when Pexels rate-limits this client; do not retry the provider."""


def _pexels_search(query: str, api_key: str) -> list[dict]:
    """Perform one authenticated Pexels video search; never retry a 429."""
    response = requests.get(
        PEXELS_API,
        params={"query": query, "orientation": "portrait", "per_page": 15},
        headers={"Authorization": api_key, "User-Agent": USER_AGENT},
        timeout=30,
    )
    if response.status_code == 429:
        raise PexelsRateLimited("Pexels API rate limit HTTP 429")
    response.raise_for_status()
    payload = response.json()
    videos = payload.get("videos", [])
    return videos if isinstance(videos, list) else []


def _pexels_file_candidates(video: dict) -> list[dict]:
    files = video.get("video_files") or []
    candidates = []
    for item in files:
        link = item.get("link", "")
        parsed = urlparse(link)
        if (
            item.get("file_type") == "video/mp4"
            and link.startswith("https://")
            and parsed.hostname
            and (parsed.hostname == "pexels.com" or parsed.hostname.endswith(".pexels.com"))
        ):
            candidates.append(item)
    # Prefer the highest-quality portrait rendition that remains practical to download.
    candidates.sort(
        key=lambda item: (
            0 if (item.get("height") or 0) > (item.get("width") or 0) else 1,
            abs((item.get("width") or 0) - 1080) + abs((item.get("height") or 0) - 1920),
            0 if item.get("quality") == "hd" else 1,
        )
    )
    return candidates


def _download_pexels_scene(
    scene: dict, index: int, workdir: Path, selected_ids: set[int], api_key: str
) -> tuple[Path, dict]:
    queries = _scene_search_queries(scene)[:3]
    last_error = "No relevant Pexels video result was found."
    for query in queries:
        logger.info("Pexels scene %s search: %s", index, query)
        videos = _pexels_search(query, api_key)
        for video in videos:
            video_id = video.get("id")
            if not isinstance(video_id, int) or video_id in selected_ids:
                continue
            duration = float(video.get("duration") or 0)
            if not MIN_DURATION <= duration <= MAX_DURATION:
                continue
            file_candidates = _pexels_file_candidates(video)
            for file_info in file_candidates:
                target = workdir / f"scene_{index:02d}_{video_id}.mp4"
                try:
                    response = requests.get(
                        file_info["link"], stream=True, timeout=(20, 90),
                        headers={"User-Agent": USER_AGENT},
                    )
                    response.raise_for_status()
                    declared = int(response.headers.get("Content-Length") or 0)
                    if declared > MAX_DOWNLOAD_BYTES:
                        raise RuntimeError("Pexels video exceeds the configured download limit.")
                    total = 0
                    with target.open("wb") as output:
                        for chunk in response.iter_content(chunk_size=1024 * 1024):
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > MAX_DOWNLOAD_BYTES:
                                raise RuntimeError("Pexels video exceeded the download limit.")
                            output.write(chunk)
                    measured_duration = _probe(target)
                    if not MIN_DURATION <= measured_duration <= MAX_DURATION:
                        raise RuntimeError(
                            f"Pexels clip duration {measured_duration:.1f}s is outside accepted limits."
                        )
                    source_url = video.get("url") or f"https://www.pexels.com/video/{video_id}/"
                    creator = (video.get("user") or {}).get("name") or "Pexels contributor"
                    metadata = {
                        "provider": "Pexels",
                        "title": f"Pexels video {video_id}",
                        "video_id": video_id,
                        "url": file_info["link"],
                        "size": total,
                        "duration_seconds": round(measured_duration, 2),
                        "license": "Pexels License",
                        "artist": creator,
                        "credit": f"Video by {creator} on Pexels",
                        "description": "",
                        "source_page": source_url,
                        "license_url": PEXELS_LICENSE_URL,
                    }
                    selected_ids.add(video_id)
                    logger.info("Scene %s footage selected from Pexels: %s", index, source_url)
                    return target, metadata
                except PexelsRateLimited:
                    target.unlink(missing_ok=True)
                    raise
                except requests.HTTPError as exc:
                    target.unlink(missing_ok=True)
                    if exc.response is not None and exc.response.status_code == 429:
                        raise PexelsRateLimited("Pexels video download rate limit HTTP 429") from exc
                    last_error = str(exc)
                    logger.warning("Rejected Pexels video %s: %s", video_id, exc)
                except Exception as exc:
                    last_error = str(exc)
                    target.unlink(missing_ok=True)
                    logger.warning("Rejected Pexels video %s: %s", video_id, exc)
    raise RuntimeError(f"Pexels could not provide validated footage for scene {index}: {last_error}")


def _download_pexels_scene_videos(
    scenes: list[dict], workdir: Path, api_key: str
) -> tuple[list[Path], list[dict]]:
    workdir.mkdir(parents=True, exist_ok=True)
    selected_ids: set[int] = set()
    clip_paths: list[Path] = []
    manifest: list[dict] = []
    for index, scene in enumerate(scenes, 1):
        clip, metadata = _download_pexels_scene(scene, index, workdir, selected_ids, api_key)
        clip_paths.append(clip)
        manifest.append({"scene": index, **metadata})
    return clip_paths, manifest


def download_scene_videos(scenes: list[dict], workdir: Path) -> tuple[list[Path], list[dict]]:
    """Prefer Pixabay, then configured Pexels, then verified Wikimedia Commons footage."""
    workdir.mkdir(parents=True, exist_ok=True)

    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if pixabay_key:
        pixabay_dir = workdir / "pixabay"
        try:
            clips, manifest = _download_pixabay_scene_videos(scenes, pixabay_dir, pixabay_key)
            (workdir / "footage_licenses.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            logger.info("All %s scenes sourced and validated through Pixabay.", len(clips))
            return clips, manifest
        except PixabayRateLimited as exc:
            logger.warning("Pixabay rate limit encountered; switching provider: %s", exc)
        except Exception as exc:
            logger.warning("Pixabay footage unavailable; switching provider: %s", exc)
        shutil.rmtree(pixabay_dir, ignore_errors=True)
    else:
        logger.info("PIXABAY_API_KEY is not configured; checking other video providers.")

    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    if pexels_key:
        pexels_dir = workdir / "pexels"
        try:
            clips, manifest = _download_pexels_scene_videos(scenes, pexels_dir, pexels_key)
            (workdir / "footage_licenses.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            logger.info("All %s scenes sourced and validated through Pexels.", len(clips))
            return clips, manifest
        except PexelsRateLimited as exc:
            logger.warning("Pexels rate limit encountered; switching provider: %s", exc)
        except Exception as exc:
            logger.warning("Pexels footage unavailable; switching to Wikimedia Commons: %s", exc)
        shutil.rmtree(pexels_dir, ignore_errors=True)
    else:
        logger.info("PEXELS_API_KEY is not configured; using Wikimedia Commons.")

    clips, manifest = _download_commons_scene_videos(scenes, workdir)
    for item in manifest:
        item.setdefault("provider", "Wikimedia Commons")
    (workdir / "footage_licenses.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return clips, manifest
