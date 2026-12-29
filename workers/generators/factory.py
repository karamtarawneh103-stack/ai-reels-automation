from __future__ import annotations

from pathlib import Path
import uuid
from typing import Any

from workers.generators.facebook_news_generator import (
    FacebookNewsGenerator,
    SarayaNewsFetcher,
    make_facebook_news_handler,
)
from workers.generators.gemini_client import GeminiCallBudget, GeminiClient
from workers.generators.instagram_reels_generator import (
    EdgeTTSVoiceGenerator,
    FFmpegReelRenderer,
    InstagramReelsGenerator,
    WikimediaCommonsClient,
    make_instagram_reels_handler,
)
from workers.trends.google_trends import GoogleTrendsClient
from workers.trends.radar import TrendRadar
from workers.trends.weather import OpenMeteoWeatherClient


def build_generation_handlers(
    repository: Any,
    owner_user_id: str,
    *,
    gemini_api_key: str | None = None,
    gemini_model: str | None = None,
    gemini_session: Any | None = None,
    saraya_session: Any | None = None,
    wikimedia_session: Any | None = None,
    trends_session: Any | None = None,
    weather_session: Any | None = None,
    trend_radar: Any | None = None,
    voice_generator: Any | None = None,
    renderer: Any | None = None,
    workdir_root: str | Path | None = None,
) -> dict[str, Any]:
    """Build only the Wave3B generation handlers; publishing handlers remain absent."""
    try:
        owner_user_id = str(uuid.UUID(str(owner_user_id)))
    except (TypeError, ValueError, AttributeError):
        raise ValueError("owner_user_id must be a UUID") from None

    budget = GeminiCallBudget(repository)
    gemini_client = GeminiClient(
        api_key=gemini_api_key,
        model=gemini_model,
        session=gemini_session,
        budget=budget,
    )
    radar = (
        trend_radar
        if trend_radar is not None
        else TrendRadar(
            trends_client=GoogleTrendsClient(session=trends_session),
            weather_client=OpenMeteoWeatherClient(session=weather_session),
        )
    )
    facebook_generator = FacebookNewsGenerator(
        repository=repository,
        gemini_client=gemini_client,
        source_fetcher=SarayaNewsFetcher(session=saraya_session),
        trend_radar=radar,
    )
    instagram_generator = InstagramReelsGenerator(
        repository=repository,
        wikimedia_client=WikimediaCommonsClient(session=wikimedia_session),
        voice_generator=voice_generator if voice_generator is not None else EdgeTTSVoiceGenerator(),
        renderer=renderer if renderer is not None else FFmpegReelRenderer(),
        workdir_root=workdir_root,
        gemini_client=gemini_client,
        trend_radar=radar,
    )
    return {
        "facebook_news_generate": make_facebook_news_handler(facebook_generator, owner_user_id),
        "instagram_reels_generate": make_instagram_reels_handler(instagram_generator, owner_user_id),
    }
