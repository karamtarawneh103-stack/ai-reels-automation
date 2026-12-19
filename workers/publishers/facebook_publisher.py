from __future__ import annotations

from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from workers.meta_credentials import MetaCredential
from .common import (
    EXPECTED_FACEBOOK_PAGE_ID,
    NoNetworkGraphApiClient,
    PublisherError,
    validate_publish_snapshot,
)
_REQUIRED_SCOPES = frozenset({"pages_manage_posts", "pages_manage_engagement"})


class FacebookPublisher:
    def __init__(
        self,
        credential_provider: Callable[[], MetaCredential],
        *,
        graph_client: Any | None = None,
        execution_mode: str = "dry_run",
    ) -> None:
        self._credential_provider = credential_provider
        self._graph_client = graph_client if graph_client is not None else NoNetworkGraphApiClient()
        if getattr(self._graph_client, "mock_only", False) is not True:
            raise PublisherError("mock_graph_client_required")
        self._execution_mode = execution_mode

    def handle(self, job: Mapping[str, Any], owner_user_id: str) -> dict[str, object]:
        if self._execution_mode != "dry_run" or job.get("execution_mode") != "dry_run":
            raise PublisherError("live_execution_disabled")
        snapshot = validate_publish_snapshot(job, owner_user_id, "facebook")
        variant = snapshot["variant"]
        post_type = str(variant.get("post_type") or "").lower()
        if post_type not in {"text", "photo", "video"}:
            raise PublisherError("facebook_post_type_unsupported")
        message_value = variant.get("message")
        message = message_value.strip() if isinstance(message_value, str) else ""
        if not message:
            raise PublisherError("facebook_message_missing")

        link_url = variant.get("link_url")
        if link_url is not None:
            parsed_link = urlsplit(link_url) if isinstance(link_url, str) else None
            if (
                not parsed_link
                or parsed_link.scheme != "https"
                or not parsed_link.netloc
                or parsed_link.username
                or parsed_link.password
            ):
                raise PublisherError("facebook_link_invalid")
        first_comment = variant.get("first_comment") or link_url
        if first_comment is not None:
            parsed_comment = urlsplit(first_comment) if isinstance(first_comment, str) else None
            if (
                not parsed_comment
                or parsed_comment.scheme != "https"
                or not parsed_comment.netloc
                or parsed_comment.username
                or parsed_comment.password
            ):
                raise PublisherError("facebook_first_comment_link_invalid")

        media = snapshot["media"]
        if post_type in {"photo", "video"}:
            if not snapshot["media_asset_id"] or media.get("has_public_url") is not True:
                raise PublisherError("facebook_media_unavailable")
            expected_media_type = "image" if post_type == "photo" else "video"
            expected_mime_prefix = "image/" if post_type == "photo" else "video/"
            if (
                media.get("media_type") != expected_media_type
                or not str(media.get("mime_type") or "").startswith(expected_mime_prefix)
            ):
                raise PublisherError("facebook_media_type_mismatch")

        credential = self._credential_provider()
        if not isinstance(credential, MetaCredential) or credential.platform != "facebook":
            raise PublisherError("facebook_credential_invalid")
        if credential.external_account_id != EXPECTED_FACEBOOK_PAGE_ID:
            raise PublisherError("facebook_page_mismatch")
        if not credential.access_token or not _REQUIRED_SCOPES.issubset(credential.granted_scopes):
            raise PublisherError("facebook_publish_permission_missing")

        plan = {
            "platform": "facebook",
            "target_key": "facebook_news_publish",
            "page_id": EXPECTED_FACEBOOK_PAGE_ID,
            "post_type": post_type,
            "message_char_count": len(message),
            "link_url_present": isinstance(link_url, str) and bool(link_url.strip()),
            "media_asset_id": snapshot["media_asset_id"],
            "first_comment_required": isinstance(first_comment, str) and bool(first_comment.strip()),
            "first_comment_char_count": len(first_comment) if isinstance(first_comment, str) else 0,
            "verify_after_publish": True,
            "external_request_count": 0,
            "execution_mode": "dry_run",
            "approval_id": snapshot["approval_id"],
            "payload_fingerprint": snapshot["payload_fingerprint"],
        }
        # The injected Graph client is deliberately not called in DRY_RUN.
        return {
            "status": "dry_run_completed",
            "platform": "facebook",
            "target_key": "facebook_news_publish",
            "plan": plan,
            "external_request_count": 0,
        }
