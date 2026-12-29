from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlparse

import requests


# Open-Meteo free API is for non-commercial use only.
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_HOST = "api.open-meteo.com"
OPEN_METEO_ATTRIBUTION = "Weather data by Open-Meteo.com"
OPEN_METEO_SOURCE_URL = "https://open-meteo.com/"
USER_AGENT = "HTStudioTrendRadar/1.0"
MAX_RESPONSE_BYTES = 512 * 1024
DEFAULT_TIMEOUT_SECONDS = 20.0

DAILY_FIELDS = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_sum",
    "snowfall_sum",
    "wind_gusts_10m_max",
)

JORDAN_CITIES: tuple[dict[str, Any], ...] = (
    {"key": "amman", "name_en": "Amman", "name_ar": "عمّان", "latitude": 31.9539, "longitude": 35.9106},
    {"key": "irbid", "name_en": "Irbid", "name_ar": "إربد", "latitude": 32.5568, "longitude": 35.8469},
    {"key": "zarqa", "name_en": "Zarqa", "name_ar": "الزرقاء", "latitude": 32.0728, "longitude": 36.0880},
    {"key": "aqaba", "name_en": "Aqaba", "name_ar": "العقبة", "latitude": 29.5321, "longitude": 35.0063},
    {"key": "karak", "name_en": "Karak", "name_ar": "الكرك", "latitude": 31.1853, "longitude": 35.7048},
)


class WeatherSourceError(RuntimeError):
    def __init__(self, error_code: str, *, retryable: bool) -> None:
        self.error_code = error_code
        self.retryable = retryable
        super().__init__(error_code)


@dataclass(frozen=True)
class WeatherSignal:
    city_key: str
    city_en: str
    city_ar: str
    date: str
    events: tuple[str, ...]
    summary_ar: str
    metrics: dict[str, float | int | None]
    attribution: str = OPEN_METEO_ATTRIBUTION
    source_url: str = OPEN_METEO_SOURCE_URL

    def to_dict(self) -> dict[str, Any]:
        return {
            "city_key": self.city_key,
            "city_en": self.city_en,
            "city_ar": self.city_ar,
            "date": self.date,
            "events": list(self.events),
            "summary_ar": self.summary_ar,
            "metrics": dict(self.metrics),
            "attribution": self.attribution,
            "source_url": self.source_url,
        }


def _is_allowed_weather_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == OPEN_METEO_HOST
        and not parsed.username
        and not parsed.password
    )


def _float_at(values: Any, index: int) -> float | None:
    if not isinstance(values, list) or index >= len(values):
        return None
    raw = values[index]
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _int_at(values: Any, index: int) -> int | None:
    val = _float_at(values, index)
    return int(val) if val is not None else None


def _event_label_ar(event: str, metrics: Mapping[str, float | int | None]) -> str:
    if event == "snow":
        return f"تساقط ثلوج ({metrics['snowfall_sum']} سم)"
    if event == "heavy_rain":
        return f"أمطار غزيرة ({metrics['precipitation_sum']} ملم)"
    if event == "frost":
        return f"صقيع وانخفاض الحرارة إلى {metrics['temperature_2m_min']}°م"
    if event == "heatwave":
        return f"موجة حر وارتفاع الحرارة إلى {metrics['temperature_2m_max']}°م"
    if event == "strong_wind":
        return f"رياح قوية بهبات تصل إلى {metrics['wind_gusts_10m_max']} كم/س"
    return event


def _signals_for_city(city: Mapping[str, Any], payload: Mapping[str, Any]) -> list[WeatherSignal]:
    daily = payload.get("daily")
    if not isinstance(daily, Mapping):
        return []
    dates = daily.get("time")
    if not isinstance(dates, list):
        return []

    signals: list[WeatherSignal] = []
    for index, raw_date in enumerate(dates[:3]):
        day_str = str(raw_date or "").strip()
        if not day_str:
            continue
        weather_code = _int_at(daily.get("weather_code"), index)
        temp_max = _float_at(daily.get("temperature_2m_max"), index)
        temp_min = _float_at(daily.get("temperature_2m_min"), index)
        precip = _float_at(daily.get("precipitation_sum"), index)
        snowfall = _float_at(daily.get("snowfall_sum"), index)
        wind_gusts = _float_at(daily.get("wind_gusts_10m_max"), index)

        events: list[str] = []
        if snowfall is not None and snowfall > 0:
            events.append("snow")
        if precip is not None and precip >= 20:
            events.append("heavy_rain")
        if temp_min is not None and temp_min <= 0:
            events.append("frost")
        if temp_max is not None and temp_max >= 40:
            events.append("heatwave")
        if wind_gusts is not None and wind_gusts >= 70:
            events.append("strong_wind")

        if not events:
            continue

        metrics: dict[str, float | int | None] = {
            "weather_code": weather_code,
            "temperature_2m_max": temp_max,
            "temperature_2m_min": temp_min,
            "precipitation_sum": precip,
            "snowfall_sum": snowfall,
            "wind_gusts_10m_max": wind_gusts,
        }
        parts = [_event_label_ar(event, metrics) for event in events]
        summary_ar = f"تنبيه جوي في {city['name_ar']} بتاريخ {day_str}: " + "، ".join(parts)
        signals.append(
            WeatherSignal(
                city_key=str(city["key"]),
                city_en=str(city["name_en"]),
                city_ar=str(city["name_ar"]),
                date=day_str,
                events=tuple(events),
                summary_ar=summary_ar,
                metrics=metrics,
            )
        )
    return signals


def parse_weather_signals(
    payload: Any,
    cities: tuple[dict[str, Any], ...] = JORDAN_CITIES,
) -> list[WeatherSignal]:
    if isinstance(payload, Mapping):
        entries: list[Mapping[str, Any]] = [payload]
    elif isinstance(payload, list):
        entries = [item for item in payload if isinstance(item, Mapping)]
    else:
        return []

    signals: list[WeatherSignal] = []
    for city, entry in zip(cities, entries):
        signals.extend(_signals_for_city(city, entry))
    return signals


class OpenMeteoWeatherClient:
    """Reads 3-day Jordan weather forecasts from Open-Meteo (non-commercial free API)."""

    def __init__(
        self,
        *,
        session: Any | None = None,
        url: str = OPEN_METEO_URL,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        cities: tuple[dict[str, Any], ...] = JORDAN_CITIES,
    ) -> None:
        if not _is_allowed_weather_url(url):
            raise ValueError("Open-Meteo URL must use HTTPS on api.open-meteo.com.")
        self._session = session or requests.Session()
        self._url = url
        self._timeout = max(2.0, min(float(timeout_seconds), 20.0))
        self._cities = cities

    def fetch_signals(self) -> list[WeatherSignal]:
        params = {
            "latitude": ",".join(str(city["latitude"]) for city in self._cities),
            "longitude": ",".join(str(city["longitude"]) for city in self._cities),
            "daily": ",".join(DAILY_FIELDS),
            "forecast_days": 3,
            "timezone": "Asia/Amman",
        }
        try:
            response = self._session.get(
                self._url,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise WeatherSourceError("weather_network_error", retryable=True) from None
        except Exception:
            raise WeatherSourceError("weather_transport_error", retryable=True) from None

        final_url = str(getattr(response, "url", self._url) or self._url)
        if not _is_allowed_weather_url(final_url):
            raise WeatherSourceError("weather_redirect_off_domain", retryable=False)

        status = int(getattr(response, "status_code", 0) or 0)
        if 300 <= status < 400:
            raise WeatherSourceError("weather_redirect_blocked", retryable=False)
        if 400 <= status < 500:
            raise WeatherSourceError("weather_http_4xx", retryable=False)
        if status >= 500 or status == 0:
            raise WeatherSourceError("weather_http_5xx", retryable=True)
        if not 200 <= status < 300:
            raise WeatherSourceError("weather_http_unexpected", retryable=False)

        headers = getattr(response, "headers", None) or {}
        content_length = headers.get("Content-Length") or headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > MAX_RESPONSE_BYTES:
                    raise WeatherSourceError("weather_response_too_large", retryable=False)
            except ValueError:
                pass

        try:
            payload = response.json()
        except Exception:
            raw_text = getattr(response, "text", "")
            try:
                payload = json.loads(raw_text)
            except Exception:
                raise WeatherSourceError("weather_invalid_json", retryable=True) from None

        return parse_weather_signals(payload, self._cities)
