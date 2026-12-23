"""Single source of truth for the Meta Graph API version used by the control API.

Every control-API call to graph.facebook.com (OAuth, verification, statistics,
content library and Publish Now) resolves its version here, from the
``META_GRAPH_VERSION`` environment variable. There is deliberately no built-in
fallback: a missing or malformed value must fail closed instead of silently
calling an older Graph API version.
"""
from __future__ import annotations

import os
import re
from typing import Mapping

GRAPH_VERSION_ENV = "META_GRAPH_VERSION"
_GRAPH_VERSION_PATTERN = re.compile(r"v\d+\.\d+")


def is_valid_graph_version(value: object) -> bool:
    """Return True only for an exact ``v<major>.<minor>`` version string."""
    return isinstance(value, str) and bool(_GRAPH_VERSION_PATTERN.fullmatch(value))


def configured_graph_version(environ: Mapping[str, str] | None = None) -> str | None:
    """Return the configured Graph API version, or None when it is missing or malformed."""
    env = os.environ if environ is None else environ
    value = str(env.get(GRAPH_VERSION_ENV, "") or "").strip()
    return value if is_valid_graph_version(value) else None
