from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import requests


GOOGLE_TRENDS_RSS_URL = "https://trends.google.com/trending/rss?geo=JO"
GOOGLE_TRENDS_HOST = "trends.google.com"
HT_NAMESPACE = "https://trends.google.com/trending/rss"
USER_AGENT = "HTStudioTrendRadar/1.0"
MAX_RESPONSE_BYTES = 512 * 1024
DEFAULT_TIMEOUT_SECONDS = 20.0
_UNSAFE_XML_PATTERN = re.compile(r"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
_NS = {"ht": HT_NAMESPACE}


class TrendSourceError(RuntimeError):
    def __init__(self, error_code: str, *, retryable: bool) -> None:
        self.error_code = error_code
        self.retryable = retryable
        super().__init__(error_code)


@dataclass(frozen=True)
class TrendEvidence:
    title: str
    snippet: str
    url: str
    source: str

    def to_dict(self) -> dict[str, str]:
        return {
            "title": self.title,
            "snippet": self.snippet,
            "url": self.url,
            "source": self.source,
        }


@dataclass(frozen=True)
class GoogleTrendItem:
    title: str
    approx_traffic: int
    pub_date: str
    evidence: tuple[TrendEvidence, ...]


def _is_allowed_trends_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == GOOGLE_TRENDS_HOST
        and not parsed.username
        and not parsed.password
    )


def _is_valid_https_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and not parsed.username
        and not parsed.password
    )


def _parse_approx_traffic(raw: str) -> int:
    digits = re.sub(r"[^0-9]", "", str(raw or ""))
    if not digits:
        return 0
    try:
        return max(0, int(digits))
    except ValueError:
        return 0


def _child_text(element: ET.Element, tag: str) -> str:
    node = element.find(tag, _NS)
    if node is None or node.text is None:
        return ""
    return " ".join(node.text.split()).strip()


def parse_google_trends_rss(xml_payload: str | bytes) -> list[GoogleTrendItem]:
    if isinstance(xml_payload, bytes):
        if len(xml_payload) > MAX_RESPONSE_BYTES:
            raise TrendSourceError("trends_response_too_large", retryable=False)
        try:
            text = xml_payload.decode("utf-8")
        except UnicodeDecodeError:
            raise TrendSourceError("trends_encoding_invalid", retryable=False) from None
    elif isinstance(xml_payload, str):
        encoded = xml_payload.encode("utf-8")
        if len(encoded) > MAX_RESPONSE_BYTES:
            raise TrendSourceError("trends_response_too_large", retryable=False)
        text = xml_payload
    else:
        raise TrendSourceError("trends_payload_invalid", retryable=False)

    if not text.strip():
        raise TrendSourceError("trends_payload_empty", retryable=True)
    if _UNSAFE_XML_PATTERN.search(text) or "doctype" in text.lower() or "entity" in text.lower():
        if re.search(r"(?i)<!\s*(doctype|entity)", text) or re.search(r"(?i)\b(doctype|entity)\b", text):
            raise TrendSourceError("trends_unsafe_xml_rejected", retryable=False)

    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise TrendSourceError("trends_xml_parse_error", retryable=True) from None

    channel = root.find("channel")
    if channel is None:
        raise TrendSourceError("trends_rss_channel_missing", retryable=True)

    items: list[GoogleTrendItem] = []
    for item_el in channel.findall("item"):
        title = _child_text(item_el, "title")[:200]
        if not title:
            continue
        approx_traffic = _parse_approx_traffic(_child_text(item_el, "ht:approx_traffic"))
        pub_date = _child_text(item_el, "pubDate")[:80]

        evidence_list: list[TrendEvidence] = []
        for news_el in item_el.findall("ht:news_item", _NS)[:3]:
            news_title = _child_text(news_el, "ht:news_item_title")[:300]
            news_snippet = _child_text(news_el, "ht:news_item_snippet")[:600]
            news_url = _child_text(news_el, "ht:news_item_url")[:1000]
            news_source = _child_text(news_el, "ht:news_item_source")[:120]
            if not news_title or not _is_valid_https_url(news_url):
                continue
            evidence_list.append(
                TrendEvidence(
                    title=news_title,
                    snippet=news_snippet,
                    url=news_url,
                    source=news_source,
                )
            )

        items.append(
            GoogleTrendItem(
                title=title,
                approx_traffic=approx_traffic,
                pub_date=pub_date,
                evidence=tuple(evidence_list),
            )
        )
    return items


class GoogleTrendsClient:
    """Fetches official Google Trends RSS for Jordan with strict host, size, and XML guards."""

    def __init__(
        self,
        *,
        session: Any | None = None,
        url: str = GOOGLE_TRENDS_RSS_URL,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if not _is_allowed_trends_url(url):
            raise ValueError("Google Trends RSS URL must use HTTPS on trends.google.com.")
        self._session = session or requests.Session()
        self._url = url
        self._timeout = max(2.0, min(float(timeout_seconds), 20.0))

    def _read_bounded_bytes(self, response: Any) -> bytes:
        headers = getattr(response, "headers", None) or {}
        content_length = headers.get("Content-Length") or headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > MAX_RESPONSE_BYTES:
                    raise TrendSourceError("trends_response_too_large", retryable=False)
            except ValueError:
                pass
        if hasattr(response, "iter_content"):
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8")
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    raise TrendSourceError("trends_response_too_large", retryable=False)
                chunks.append(chunk)
            if chunks:
                return b"".join(chunks)
        raw_content = getattr(response, "content", None)
        if isinstance(raw_content, (bytes, bytearray)) and raw_content:
            if len(raw_content) > MAX_RESPONSE_BYTES:
                raise TrendSourceError("trends_response_too_large", retryable=False)
            return bytes(raw_content)
        raw_text = getattr(response, "text", "")
        if isinstance(raw_text, str):
            encoded = raw_text.encode("utf-8")
            if len(encoded) > MAX_RESPONSE_BYTES:
                raise TrendSourceError("trends_response_too_large", retryable=False)
            return encoded
        return b""

    def fetch_trends(self) -> list[GoogleTrendItem]:
        try:
            response = self._session.get(
                self._url,
                headers={"User-Agent": USER_AGENT},
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise TrendSourceError("trends_network_error", retryable=True) from None
        except Exception:
            raise TrendSourceError("trends_transport_error", retryable=True) from None

        final_url = str(getattr(response, "url", self._url) or self._url)
        if not _is_allowed_trends_url(final_url):
            raise TrendSourceError("trends_redirect_off_domain", retryable=False)

        status = int(getattr(response, "status_code", 0) or 0)
        if 300 <= status < 400:
            raise TrendSourceError("trends_redirect_blocked", retryable=False)
        if 400 <= status < 500:
            raise TrendSourceError("trends_http_4xx", retryable=False)
        if status >= 500 or status == 0:
            raise TrendSourceError("trends_http_5xx", retryable=True)
        if not 200 <= status < 300:
            raise TrendSourceError("trends_http_unexpected", retryable=False)

        raw_bytes = self._read_bounded_bytes(response)
        return parse_google_trends_rss(raw_bytes)
