from __future__ import annotations

from typing import Any, Callable, Mapping

from workers.meta_credentials import MetaCredential
from .common import NoNetworkGraphApiClient, PublisherError, validate_publish_snapshot


_REQUIRED_SCOPES = frozenset({"instagram_basic", "instagram_content_publish"})


class InstagramPublisher:
    def __init__(
        self,
        credential_provider: Callable[[], MetaCredential],
        *,
        graph_client: Any | None = None,
        execution_mode: str = "dry_run",
        max_poll_attempts: int = 5,
    ) -> None:
        self._credential_provider = credential_provider
        self._graph_client = graph_client if graph_client is not None else NoNetworkGraphApiClient()
        if getattr(self._graph_client, "mock_only", False) is not True:
            raise PublisherError("mock_graph_client_required")
        self._execution_mode = execution_mode
        self._max_poll_attempts = max_poll_attempts

    def handle(self, job: Mapping[str, Any], owner_user_id: str) -> dict[str, object]:
        if self._execution_mode != "dry_run" or job.get("execution_mode") != "dry_run":
            raise PublisherError("live_execution_disabled")
        if type(self._max_poll_attempts) is not int or not 1 <= self._max_poll_attempts <= 5:
            raise PublisherError("invalid_poll_limit")
        snapshot = validate_publish_snapshot(job, owner_user_id, "instagram")
        variant = snapshot["variant"]
        if str(variant.get("post_type") or "").lower() != "reel":
            raise PublisherError("instagram_post_type_unsupported")
        caption = variant.get("caption")
        if not isinstance(caption, str) or not caption.strip() or len(caption) > 2200:
            raise PublisherError("instagram_caption_invalid")
        hashtags = variant.get("hashtags") or []
        if not isinstance(hashtags, list) or len(hashtags) > 30:
            raise PublisherError("instagram_hashtags_invalid")

        media = snapshot["media"]
        duration = media.get("duration_sec")
        aspect_ratio = media.get("aspect_ratio")
        try:
            valid_aspect_ratio = abs(float(aspect_ratio) - (9 / 16)) <= 0.01
        except (TypeError, ValueError):
            valid_aspect_ratio = False
        if (
            media.get("media_type") != "video"
            or media.get("mime_type") != "video/mp4"
            or not snapshot["media_asset_id"]
            or media.get("has_public_url") is not True
            or type(duration) not in (int, float)
            or not 3 <= float(duration) <= 90
            or not valid_aspect_ratio
        ):
            raise PublisherError("instagram_media_unavailable")

        credential = self._credential_provider()
        if not isinstance(credential, MetaCredential) or credential.platform != "instagram":
            raise PublisherError("instagram_credential_invalid")
        if not credential.external_account_id or not credential.access_token:
            raise PublisherError("instagram_account_unavailable")
        if not _REQUIRED_SCOPES.issubset(credential.granted_scopes):
            raise PublisherError("instagram_publish_permission_missing")

        plan = {
            "platform": "instagram",
            "target_key": "instagram_reels_publish",
            "instagram_account_id": credential.external_account_id,
            "container_type": "REELS",
            "caption_char_count": len(caption),
            "media_asset_id": snapshot["media_asset_id"],
            "poll_max_attempts": self._max_poll_attempts,
            "publish_container_after_finished": True,
            "verify_after_publish": True,
            "external_request_count": 0,
            "execution_mode": "dry_run",
            "approval_id": snapshot["approval_id"],
            "payload_fingerprint": snapshot["payload_fingerprint"],
        }
        # The injected Graph client is deliberately not called in DRY_RUN.
        return {
            "status": "dry_run_completed",
            "platform": "instagram",
            "target_key": "instagram_reels_publish",
            "plan": plan,
            "external_request_count": 0,
        }
