"""Reusable content sanitization and cross-platform metrics normalization helpers."""
from __future__ import annotations

import re
from typing import Any, Mapping

_CREDITS_SPLIT_RE = re.compile(
    r"\r?\n\s*Footage credits\s*:.*",
    flags=re.IGNORECASE | re.DOTALL,
)


def strip_legacy_credits(text: Any) -> str:
    """Remove legacy Pixabay 'Footage credits:' blocks from displayed captions.

    Does not modify published posts on provider servers; intended for display
    sanitization and new-content hygiene only.
    """
    value = str(text or "")
    lowered = value.lower()
    if "footage credits:" not in lowered and "pixabay.com/videos/" not in lowered:
        return value
    cleaned = _CREDITS_SPLIT_RE.split(value, maxsplit=1)[0]
    cleaned_lines = [
        line
        for line in cleaned.splitlines()
        if "pixabay.com/videos/" not in line.lower()
        and "pixabay content license" not in line.lower()
    ]
    return "\n".join(cleaned_lines).rstrip()


def _to_int_or_none(value: Any) -> int | None:
    """Convert non-negative numeric counters to int while preserving None vs 0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    return None


def normalize_post_metrics(platform: str, entry: Mapping[str, Any]) -> dict[str, int | None]:
    """Return uniform post counters without conflating unavailable (None) with zero (0)."""
    if not isinstance(entry, Mapping):
        return {"view_count": None, "like_count": None, "comments_count": None, "shares_count": None}

    if platform == "facebook":
        reactions = ((entry.get("reactions") or {}).get("summary") or {}).get("total_count")
        comments = ((entry.get("comments") or {}).get("summary") or {}).get("total_count")
        shares = (entry.get("shares") or {}).get("count")
        return {
            "view_count": None,
            "like_count": _to_int_or_none(reactions),
            "comments_count": _to_int_or_none(comments),
            "shares_count": _to_int_or_none(shares),
        }

    if platform == "instagram":
        return {
            "view_count": _to_int_or_none(entry.get("view_count") or entry.get("plays")),
            "like_count": _to_int_or_none(entry.get("like_count")),
            "comments_count": _to_int_or_none(entry.get("comments_count")),
            "shares_count": None,
        }

    if platform == "youtube":
        stats = entry.get("statistics") if isinstance(entry.get("statistics"), Mapping) else entry
        return {
            "view_count": _to_int_or_none(stats.get("viewCount") if "viewCount" in stats else stats.get("view_count")),
            "like_count": _to_int_or_none(stats.get("likeCount") if "likeCount" in stats else stats.get("like_count")),
            "comments_count": _to_int_or_none(
                stats.get("commentCount") if "commentCount" in stats else stats.get("comments_count")
            ),
            "shares_count": None,
        }

    return {"view_count": None, "like_count": None, "comments_count": None, "shares_count": None}
