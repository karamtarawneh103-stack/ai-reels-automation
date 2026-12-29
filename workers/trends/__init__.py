"""Free local Jordan trend radar (Google Trends RSS + Open-Meteo weather signals)."""

from workers.trends.google_trends import (
    GOOGLE_TRENDS_RSS_URL,
    GoogleTrendItem,
    GoogleTrendsClient,
    TrendEvidence,
    TrendSourceError,
    parse_google_trends_rss,
)
from workers.trends.radar import (
    DEFAULT_SENSITIVE_KEYWORDS,
    RadarTopic,
    TrendRadar,
    build_radar,
    summarize_radar_topics,
)
from workers.trends.weather import (
    JORDAN_CITIES,
    OPEN_METEO_ATTRIBUTION,
    OPEN_METEO_URL,
    OpenMeteoWeatherClient,
    WeatherSignal,
    WeatherSourceError,
    parse_weather_signals,
)

__all__ = [
    "DEFAULT_SENSITIVE_KEYWORDS",
    "GOOGLE_TRENDS_RSS_URL",
    "GoogleTrendItem",
    "GoogleTrendsClient",
    "JORDAN_CITIES",
    "OPEN_METEO_ATTRIBUTION",
    "OPEN_METEO_URL",
    "OpenMeteoWeatherClient",
    "RadarTopic",
    "TrendEvidence",
    "TrendRadar",
    "TrendSourceError",
    "WeatherSignal",
    "WeatherSourceError",
    "build_radar",
    "parse_google_trends_rss",
    "parse_weather_signals",
    "summarize_radar_topics",
]
