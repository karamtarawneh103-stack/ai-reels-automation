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
    OCCASION_SCORE_BOOST,
    OCCASIONS_PATH,
    RadarTopic,
    TrendRadar,
    active_occasions,
    apply_occasion_boost,
    build_radar,
    load_occasions,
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
    "OCCASIONS_PATH",
    "OCCASION_SCORE_BOOST",
    "OPEN_METEO_ATTRIBUTION",
    "OPEN_METEO_URL",
    "OpenMeteoWeatherClient",
    "RadarTopic",
    "TrendEvidence",
    "TrendRadar",
    "TrendSourceError",
    "WeatherSignal",
    "WeatherSourceError",
    "active_occasions",
    "apply_occasion_boost",
    "build_radar",
    "load_occasions",
    "parse_google_trends_rss",
    "parse_weather_signals",
    "summarize_radar_topics",
]
