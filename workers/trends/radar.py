from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from workers.generators.offline_reel_scripts import normalize_arabic_text
from workers.trends.google_trends import GoogleTrendItem, GoogleTrendsClient
from workers.trends.weather import (
    OPEN_METEO_ATTRIBUTION,
    OPEN_METEO_SOURCE_URL,
    OpenMeteoWeatherClient,
    WeatherSignal,
)


_ARABIC_LETTER_RE = re.compile(r"[\u0621-\u064A]")

DEFAULT_SENSITIVE_KEYWORDS: tuple[str, ...] = (
    "وفاة",
    "وفيات",
    "مقتل",
    "قتل",
    "جريمة",
    "جرائم",
    "محكمة",
    "محاكمة",
    "إعدام",
    "إرهاب",
    "إرهابي",
    "تفجير",
    "حادث",
    "حوادث",
    "انتحار",
    "اغتصاب",
    "مخدرات",
    "اعتقال",
    "سجن",
    "ضحايا",
    "مجزرة",
    "قصف",
    "اغتيال",
    "خطف",
    "دهس",
    "غرق",
    "حريق",
    "طعن",
    "إطلاق نار",
)

_WEATHER_KEYWORDS: tuple[str, ...] = (
    "طقس",
    "منخفض",
    "كتلة هوائية",
    "شتاء",
    "أمطار",
    "مطر",
    "ثلج",
    "ثلوج",
    "صقيع",
    "رياح",
    "عاصفة",
    "موجة حر",
    "أرصاد",
    "طقس العرب",
    "أجواء",
    "درجات الحرارة",
)

_RECURRENCE_BOOST = 500
_WEATHER_SIGNAL_BOOST = 2000


@dataclass(frozen=True)
class RadarTopic:
    topic_id: str
    query: str
    score: int
    approx_traffic: int
    kind: str
    evidence: tuple[dict[str, str], ...]
    sensitive: bool
    attribution: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "topic_id": self.topic_id,
            "query": self.query,
            "score": self.score,
            "approx_traffic": self.approx_traffic,
            "kind": self.kind,
            "evidence": [dict(item) for item in self.evidence],
            "sensitive": self.sensitive,
        }
        if self.attribution:
            data["attribution"] = self.attribution
        return data

    def to_summary_dict(self) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "topic_id": self.topic_id,
            "query": self.query,
            "score": self.score,
            "approx_traffic": self.approx_traffic,
            "kind": self.kind,
            "sensitive": self.sensitive,
            "evidence_count": len(self.evidence),
        }
        if self.attribution:
            summary["attribution"] = self.attribution
        return summary


def _has_arabic_text(value: str) -> bool:
    return len(_ARABIC_LETTER_RE.findall(str(value or ""))) >= 2


def _tokens(value: str) -> set[str]:
    return {token for token in normalize_arabic_text(value).split() if len(token) > 1}


def _jaccard_similarity(left: str, right: str) -> float:
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _deterministic_topic_id(query: str) -> str:
    normalized = normalize_arabic_text(query) or str(query).strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _matches_keywords(texts: Sequence[str], normalized_keywords: Sequence[str]) -> bool:
    for text in texts:
        normalized = normalize_arabic_text(text)
        if not normalized:
            continue
        padded = f" {normalized} "
        for keyword in normalized_keywords:
            if not keyword:
                continue
            if f" {keyword} " in padded:
                return True
    return False


def _weather_signal_evidence(signals: Sequence[WeatherSignal]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for signal in signals:
        items.append({
            "title": f"حالة الطقس في {signal.city_ar} ({signal.date})",
            "snippet": f"{signal.summary_ar}. {OPEN_METEO_ATTRIBUTION}",
            "url": OPEN_METEO_SOURCE_URL,
            "source": OPEN_METEO_ATTRIBUTION,
        })
    return items


def build_radar(
    trends: Sequence[GoogleTrendItem],
    weather_signals: Sequence[WeatherSignal] | None = None,
    *,
    sensitive_keywords: Sequence[str] | None = None,
) -> list[RadarTopic]:
    """Merge Google Trends RSS items and Open-Meteo weather signals into ranked topics."""
    signals = list(weather_signals or [])
    norm_sensitive = [
        normalize_arabic_text(keyword)
        for keyword in (sensitive_keywords if sensitive_keywords is not None else DEFAULT_SENSITIVE_KEYWORDS)
        if normalize_arabic_text(keyword)
    ]
    norm_weather = [
        normalize_arabic_text(keyword)
        for keyword in _WEATHER_KEYWORDS
        if normalize_arabic_text(keyword)
    ]

    # Step 1: Filter out trends without at least one Arabic news evidence item.
    eligible: list[GoogleTrendItem] = []
    for trend in trends:
        if not trend.evidence:
            continue
        has_arabic_news = any(
            _has_arabic_text(ev.title) or _has_arabic_text(ev.snippet)
            for ev in trend.evidence
        )
        if not has_arabic_news:
            continue
        eligible.append(trend)

    # Step 2: Merge similar trends using normalize_arabic_text and Jaccard >= 0.5.
    clusters: list[dict[str, Any]] = []
    for trend in eligible:
        matched_cluster = None
        for cluster in clusters:
            if _jaccard_similarity(trend.title, cluster["query"]) >= 0.5:
                matched_cluster = cluster
                break
        if matched_cluster is None:
            clusters.append({
                "query": trend.title,
                "best_traffic": int(trend.approx_traffic),
                "approx_traffic": int(trend.approx_traffic),
                "merge_count": 1,
                "evidence_by_url": {ev.url: ev.to_dict() for ev in trend.evidence},
            })
        else:
            if int(trend.approx_traffic) > matched_cluster["best_traffic"]:
                matched_cluster["query"] = trend.title
                matched_cluster["best_traffic"] = int(trend.approx_traffic)
            matched_cluster["approx_traffic"] += int(trend.approx_traffic)
            matched_cluster["merge_count"] += 1
            for ev in trend.evidence:
                matched_cluster["evidence_by_url"].setdefault(ev.url, ev.to_dict())

    # Step 3: Score, classify kind & sensitivity, and attach weather signals.
    topics: list[RadarTopic] = []
    has_weather_topic = False
    weather_evidence = _weather_signal_evidence(signals) if signals else []

    for cluster in clusters:
        evidence_items = list(cluster["evidence_by_url"].values())
        check_texts = [cluster["query"]] + [
            f"{item['title']} {item['snippet']}" for item in evidence_items
        ]
        is_weather = _matches_keywords(check_texts, norm_weather)
        is_sensitive = _matches_keywords(check_texts, norm_sensitive)

        score = int(cluster["approx_traffic"])
        if cluster["merge_count"] > 1:
            score += (cluster["merge_count"] - 1) * _RECURRENCE_BOOST

        attribution: str | None = None
        if is_weather:
            has_weather_topic = True
            if signals:
                score += _WEATHER_SIGNAL_BOOST * len(signals)
                attribution = OPEN_METEO_ATTRIBUTION
                existing_urls = {item["url"] for item in evidence_items}
                for item in weather_evidence:
                    if item["url"] not in existing_urls:
                        evidence_items.append(item)
                        existing_urls.add(item["url"])

        topics.append(
            RadarTopic(
                topic_id=_deterministic_topic_id(cluster["query"]),
                query=cluster["query"],
                score=score,
                approx_traffic=int(cluster["approx_traffic"]),
                kind="weather" if is_weather else "news",
                evidence=tuple(evidence_items),
                sensitive=is_sensitive,
                attribution=attribution,
            )
        )

    if signals and not has_weather_topic:
        cities_ar = " و".join(dict.fromkeys(signal.city_ar for signal in signals))
        query = f"حالة الطقس في الأردن ({cities_ar})"
        topics.append(
            RadarTopic(
                topic_id=_deterministic_topic_id(query),
                query=query,
                score=_WEATHER_SIGNAL_BOOST * len(signals),
                approx_traffic=0,
                kind="weather",
                evidence=tuple(weather_evidence),
                sensitive=False,
                attribution=OPEN_METEO_ATTRIBUTION,
            )
        )

    topics.sort(key=lambda item: (-item.score, -item.approx_traffic, item.topic_id))
    return topics


def summarize_radar_topics(topics: Sequence[RadarTopic], *, limit: int = 5) -> list[dict[str, Any]]:
    bounded = max(0, min(int(limit), 5))
    return [topic.to_summary_dict() for topic in topics[:bounded]]


class TrendRadar:
    """Computes live Jordan trend radar topics on demand without database storage."""

    def __init__(
        self,
        *,
        trends_client: GoogleTrendsClient | None = None,
        weather_client: OpenMeteoWeatherClient | None = None,
        sensitive_keywords: Sequence[str] | None = None,
    ) -> None:
        self._trends = trends_client or GoogleTrendsClient()
        self._weather = weather_client or OpenMeteoWeatherClient()
        self._sensitive_keywords = sensitive_keywords

    def fetch_topics(self) -> list[RadarTopic]:
        trends = self._trends.fetch_trends()
        try:
            weather_signals = self._weather.fetch_signals()
        except Exception:
            weather_signals = []
        return build_radar(
            trends,
            weather_signals,
            sensitive_keywords=self._sensitive_keywords,
        )
