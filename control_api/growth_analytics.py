"""Growth analytics: which content brings new followers.

Read live from the platforms' own reporting APIs; nothing is stored. The numbers
are reported as the platform gives them, and a rate is shown only when there are
enough views behind it to mean something.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

import re

import httpx

YOUTUBE_ANALYTICS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
YOUTUBE_VIDEOS_URL = "https://youtube.googleapis.com/youtube/v3/videos"
YOUTUBE_ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
ALLOWED_DAYS = (7, 28, 90)
# A "new subscribers per 1,000 views" rate below this many views is noise.
MIN_VIEWS_FOR_RATE = 100
# Ranking content against itself needs a few comparable videos.
MIN_VIDEOS_FOR_RANKING = 3
MAX_VIDEOS = 50
# What each Meta platform must have granted before its growth numbers can be read.
META_INSIGHTS_SCOPES = {"facebook": "read_insights", "instagram": "instagram_manage_insights"}
# How a missing permission is obtained. Facebook's read_insights is not requested during
# OAuth because it is not enabled in the Meta app; reconnecting does not grant it. Instagram signs in through a Facebook Login for Business configuration, so its
# permissions are set in the Meta app, not requested by this service
# (oauth_providers.build_authorization_url sends config_id and no scope).
PERMISSION_SOURCE = {"youtube": "reconnect", "facebook": "meta_app", "instagram": "login_configuration"}

_VIDEO_METRICS = ("views", "estimatedMinutesWatched", "subscribersGained", "likes", "comments", "shares")


class AnalyticsError(Exception):
    """A platform refused or failed a report; ``code`` says which way.

    ``reasons`` are the platform's own short machine reasons (for the log only);
    its free-text message is never kept.
    """

    def __init__(self, code: str, reasons: Sequence[str] = ()) -> None:
        super().__init__(code)
        self.code = code
        self.reasons = tuple(reasons)


_REASON = re.compile(r"^[A-Za-z_]{1,48}$")
# Google answers 403 for three different things; only the reason tells them apart.
_API_DISABLED_REASONS = frozenset({"accessNotConfigured", "SERVICE_DISABLED"})
_SCOPE_REASONS = frozenset({"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"})


def _error_reasons(response: httpx.Response) -> list[str]:
    """The machine reasons in a Google API error body: errors[].reason, details[].reason, status."""
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return []
    if not isinstance(error, dict):
        return []
    found: list[str] = []
    for key in ("errors", "details"):
        items = error.get(key)
        for item in items if isinstance(items, list) else []:
            reason = item.get("reason") if isinstance(item, dict) else None
            if isinstance(reason, str) and _REASON.match(reason) and reason not in found:
                found.append(reason)
    status = error.get("status")
    if isinstance(status, str) and _REASON.match(status) and status not in found:
        found.append(status)
    return found


def report_period(days: int, today: date | None = None) -> tuple[date, date]:
    if days not in ALLOWED_DAYS:
        raise ValueError("unsupported_period")
    end = today or datetime.now(timezone.utc).date()
    return end - timedelta(days=days), end


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _rows(payload: object) -> list[dict[str, Any]]:
    """Turn the Analytics API's column headers and row arrays into dictionaries."""
    if not isinstance(payload, Mapping):
        return []
    names = [str(header.get("name")) for header in payload.get("columnHeaders") or [] if isinstance(header, Mapping)]
    return [dict(zip(names, row)) for row in payload.get("rows") or [] if isinstance(row, Sequence)]


async def _report(http: httpx.AsyncClient, access_token: str, params: Mapping[str, Any]) -> list[dict[str, Any]]:
    response = await http.get(
        YOUTUBE_ANALYTICS_URL,
        params={"ids": "channel==MINE", **params},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if response.status_code < 400:
        return _rows(response.json())
    reasons = _error_reasons(response)
    if response.status_code == 401:
        raise AnalyticsError("youtube_token_rejected", reasons)
    if response.status_code == 403:
        if _API_DISABLED_REASONS.intersection(reasons):
            # The YouTube Analytics API is switched off in the Google Cloud project of the OAuth client.
            raise AnalyticsError("youtube_analytics_api_disabled", reasons)
        if _SCOPE_REASONS.intersection(reasons):
            raise AnalyticsError("youtube_analytics_forbidden", reasons)
        raise AnalyticsError("youtube_analytics_denied", reasons)
    if response.status_code == 400:
        raise AnalyticsError("youtube_report_rejected", reasons)
    raise AnalyticsError("youtube_analytics_failed", reasons)


async def _video_report(http: httpx.AsyncClient, access_token: str, base: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Per-video numbers; the share of each video watched is added when the report allows it."""
    common = {**base, "dimensions": "video", "sort": "-views", "maxResults": MAX_VIDEOS}
    try:
        return await _report(http, access_token, {**common, "metrics": ",".join((*_VIDEO_METRICS, "averageViewPercentage"))})
    except AnalyticsError as exc:
        if exc.code != "youtube_report_rejected":
            raise
        return await _report(http, access_token, {**common, "metrics": ",".join(_VIDEO_METRICS)})


async def _video_details(http: httpx.AsyncClient, access_token: str, video_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    if not video_ids:
        return {}
    response = await http.get(
        YOUTUBE_VIDEOS_URL,
        params={"part": "snippet", "id": ",".join(video_ids), "maxResults": MAX_VIDEOS},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if response.status_code >= 400:
        return {}
    payload = response.json()
    details: dict[str, dict[str, Any]] = {}
    for item in (payload.get("items") or []) if isinstance(payload, Mapping) else []:
        if isinstance(item, Mapping) and isinstance(item.get("snippet"), Mapping):
            details[str(item.get("id"))] = {
                "title": str(item["snippet"].get("title") or ""),
                "published_at": item["snippet"].get("publishedAt"),
            }
    return details


def build_youtube_growth(
    video_rows: Sequence[Mapping[str, Any]],
    total_rows: Sequence[Mapping[str, Any]],
    status_rows: Sequence[Mapping[str, Any]] | None,
    details: Mapping[str, Mapping[str, Any]],
    start: date,
    end: date,
) -> dict[str, Any]:
    """Shape the reports into what the dashboard shows. No network, no clock."""
    items: list[dict[str, Any]] = []
    for row in video_rows:
        video_id = str(row.get("video") or "")
        if not video_id:
            continue
        views = int(_number(row.get("views")))
        gained = int(_number(row.get("subscribersGained")))
        enough = views >= MIN_VIEWS_FOR_RATE
        watched = row.get("averageViewPercentage")
        info = details.get(video_id, {})
        items.append({
            "video_id": video_id,
            "title": info.get("title") or "",
            "published_at": info.get("published_at"),
            "url": f"https://youtu.be/{video_id}",
            "views": views,
            "watch_minutes": round(_number(row.get("estimatedMinutesWatched")), 1),
            "average_view_percent": round(float(watched), 1) if isinstance(watched, (int, float)) else None,
            "subscribers_gained": gained,
            "likes": int(_number(row.get("likes"))),
            "comments": int(_number(row.get("comments"))),
            "shares": int(_number(row.get("shares"))),
            "enough_data": enough,
            "subscribers_per_1000_views": round(gained / views * 1000, 2) if enough else None,
        })

    rated = [item for item in items if item["enough_data"]]
    ranking_ready = len(rated) >= MIN_VIDEOS_FOR_RANKING
    top = sorted(rated, key=lambda item: (-item["subscribers_per_1000_views"], -item["views"]))[:3] if ranking_ready else []

    totals = total_rows[0] if total_rows else {}
    gained_total = int(_number(totals.get("subscribersGained")))
    lost_total = int(_number(totals.get("subscribersLost")))

    non_subscriber_share = None
    if status_rows:
        by_status = {str(row.get("subscribedStatus")).upper(): _number(row.get("views")) for row in status_rows}
        all_views = sum(by_status.values())
        if all_views > 0:
            non_subscriber_share = round(by_status.get("UNSUBSCRIBED", 0.0) / all_views * 100, 1)

    return {
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": (end - start).days},
        "summary": {
            "views": int(_number(totals.get("views"))),
            "watch_minutes": round(_number(totals.get("estimatedMinutesWatched")), 1),
            "subscribers_gained": gained_total,
            "subscribers_lost": lost_total,
            "net_subscribers": gained_total - lost_total,
            "non_subscriber_view_share": non_subscriber_share,
            "videos": len(items),
            "videos_with_enough_data": len(rated),
        },
        "ranking_ready": ranking_ready,
        "minimum_views_for_rate": MIN_VIEWS_FOR_RATE,
        "minimum_videos_for_ranking": MIN_VIDEOS_FOR_RANKING,
        "top_for_growth": [item["video_id"] for item in top],
        "videos": items,
    }


async def fetch_youtube_growth(
    access_token: str, *, days: int, http: httpx.AsyncClient, today: date | None = None
) -> dict[str, Any]:
    """Per-video and channel numbers for the period, with where new subscribers came from."""
    start, end = report_period(days, today)
    base = {"startDate": start.isoformat(), "endDate": end.isoformat()}
    videos, totals, by_status = await asyncio.gather(
        _video_report(http, access_token, base),
        _report(http, access_token, {**base, "metrics": "views,estimatedMinutesWatched,subscribersGained,subscribersLost"}),
        _report(http, access_token, {**base, "metrics": "views", "dimensions": "subscribedStatus"}),
        return_exceptions=True,
    )
    for required in (videos, totals):
        if isinstance(required, BaseException):
            raise required
    status_rows = None if isinstance(by_status, BaseException) else by_status
    details = await _video_details(http, access_token, [str(row.get("video")) for row in videos if row.get("video")])
    return build_youtube_growth(videos, totals, status_rows, details, start, end)


def meta_platform_status(platform: str, connection: Mapping[str, Any] | None) -> dict[str, Any]:
    """Whether a Meta platform's growth numbers can be read, from what was granted when it was connected."""
    if connection is None:
        return {"status": "not_connected"}
    needed = META_INSIGHTS_SCOPES[platform]
    granted = connection.get("granted_scopes")
    if not isinstance(granted, (list, tuple)) or needed not in granted:
        return {"status": "needs_permission", "missing": [needed], "grant_via": PERMISSION_SOURCE[platform]}
    return {"status": "not_built"}
