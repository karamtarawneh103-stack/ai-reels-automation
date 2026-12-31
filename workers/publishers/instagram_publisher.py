from __future__ import annotations

import time
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from workers.meta_credentials import MetaCredential
from .common import NoNetworkGraphApiClient, PublisherError, classify_graph_error, validate_publish_snapshot


_REQUIRED_SCOPES = frozenset({"instagram_basic", "instagram_content_publish"})


class InstagramPublisher:
    def __init__(
        self,
        credential_provider: Callable[[], MetaCredential],
        *,
        graph_client: Any | None = None,
        execution_mode: str = "dry_run",
        max_poll_attempts: int = 5,
        media_url_provider: Callable[[str, str], str] | None = None,
        poll_interval_seconds: float = 10.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._credential_provider = credential_provider
        self._graph_client = graph_client if graph_client is not None else NoNetworkGraphApiClient()
        self._execution_mode = execution_mode
        self._max_poll_attempts = max_poll_attempts
        self._media_url_provider = media_url_provider
        self._poll_interval_seconds = float(poll_interval_seconds)
        self._sleep = sleep
        if execution_mode == "dry_run" and getattr(self._graph_client, "mock_only", False) is not True:
            raise PublisherError("mock_graph_client_required")
        if execution_mode == "live" and getattr(self._graph_client, "mock_only", True) is not False:
            raise PublisherError("live_graph_client_required")
        if execution_mode not in {"dry_run", "live"}:
            raise PublisherError("publish_execution_mode_invalid")

    def handle(self, job: Mapping[str, Any], owner_user_id: str) -> dict[str, object]:
        if self._execution_mode != job.get("execution_mode"):
            raise PublisherError("publish_execution_mode_mismatch")
        if type(self._max_poll_attempts) is not int or not 1 <= self._max_poll_attempts <= 5:
            raise PublisherError("invalid_poll_limit")
        if not 0 <= self._poll_interval_seconds <= 30:
            raise PublisherError("invalid_poll_interval")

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
        expected_account_id = str(variant.get("instagram_account_id") or "").strip()
        if expected_account_id and credential.external_account_id != expected_account_id:
            raise PublisherError("instagram_account_mismatch")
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
            "execution_mode": self._execution_mode,
            "approval_id": snapshot["approval_id"],
            "payload_fingerprint": snapshot["payload_fingerprint"],
        }
        if self._execution_mode == "dry_run":
            return {
                "status": "dry_run_completed",
                "platform": "instagram",
                "target_key": "instagram_reels_publish",
                "plan": plan,
                "external_request_count": 0,
            }

        if self._media_url_provider is None:
            raise PublisherError("instagram_signed_media_url_unavailable")
        # The private 15-minute URL is created immediately before container creation.
        video_url = self._media_url_provider(owner_user_id, str(snapshot["media_asset_id"]))
        parsed_video_url = urlsplit(str(video_url or ""))
        if (
            parsed_video_url.scheme != "https"
            or not parsed_video_url.netloc
            or parsed_video_url.username
            or parsed_video_url.password
            or len(str(video_url)) > 4096
        ):
            raise PublisherError("instagram_signed_media_url_invalid")

        account_id = credential.external_account_id
        try:
            identity = self._graph_client.request("GET", f"/{account_id}", {"fields": "id,username"})
        except Exception:
            raise PublisherError("instagram_token_identity_mismatch") from None
        if not isinstance(identity, Mapping) or str(identity.get("id") or "") != account_id:
            raise PublisherError("instagram_token_identity_mismatch")

        try:
            container = self._graph_client.request(
                "POST",
                f"/{account_id}/media",
                {
                    "media_type": "REELS",
                    "video_url": str(video_url),
                    "caption": caption,
                    "share_to_feed": "true",
                },
            )
        except PublisherError as error:
            if error.error_code == "meta_publish_result_unknown":
                return {
                    "status": "uncertain",
                    "platform": "instagram",
                    "error_code": "instagram_container_create_result_unknown",
                }
            status, code = classify_graph_error(error)
            return {"status": status, "platform": "instagram", "error_code": code}
        except Exception:
            return {
                "status": "uncertain",
                "platform": "instagram",
                "error_code": "instagram_container_create_result_unknown",
            }

        container_id = container.get("id") if isinstance(container, Mapping) else None
        if not isinstance(container_id, str) or not container_id or len(container_id) > 256:
            return {
                "status": "uncertain",
                "platform": "instagram",
                "error_code": "instagram_container_id_missing",
            }

        finished = False
        try:
            for attempt in range(self._max_poll_attempts):
                if attempt:
                    self._sleep(self._poll_interval_seconds)
                state = self._graph_client.request(
                    "GET",
                    f"/{container_id}",
                    {"fields": "status_code"},
                )
                state_name = str(state.get("status_code") or "").upper() if isinstance(state, Mapping) else ""
                if state_name == "FINISHED":
                    finished = True
                    break
                if state_name in {"ERROR", "EXPIRED", "PUBLISHED"}:
                    return {
                        "status": "failed_permanent",
                        "platform": "instagram",
                        "error_code": f"instagram_container_{state_name.lower()}",
                    }
        except Exception:
            return {
                "status": "failed_permanent",
                "platform": "instagram",
                "error_code": "instagram_container_status_failed",
            }
        if not finished:
            return {
                "status": "failed_permanent",
                "platform": "instagram",
                "error_code": "instagram_container_processing_timeout",
            }

        try:
            published = self._graph_client.request(
                "POST",
                f"/{account_id}/media_publish",
                {"creation_id": container_id},
            )
        except PublisherError as error:
            if error.error_code == "meta_publish_result_unknown":
                return {
                    "status": "uncertain",
                    "platform": "instagram",
                    "error_code": "instagram_publish_result_unknown",
                }
            status, code = classify_graph_error(error)
            return {"status": status, "platform": "instagram", "error_code": code}
        except Exception:
            return {
                "status": "uncertain",
                "platform": "instagram",
                "error_code": "instagram_publish_result_unknown",
            }

        media_id = published.get("id") if isinstance(published, Mapping) else None
        if not isinstance(media_id, str) or not media_id or len(media_id) > 256:
            return {
                "status": "uncertain",
                "platform": "instagram",
                "error_code": "instagram_publish_id_missing",
            }

        # A created/published media ID is a hard boundary: read-back failures never retry.
        try:
            readback = self._graph_client.request(
                "GET",
                f"/{media_id}",
                {"fields": "id,media_type,media_product_type,permalink"},
            )
            product_type = str(readback.get("media_product_type") or "").upper() if isinstance(readback, Mapping) else ""
            media_type = str(readback.get("media_type") or "").upper() if isinstance(readback, Mapping) else ""
            if (
                not isinstance(readback, Mapping)
                or str(readback.get("id") or "") != media_id
                or product_type != "REELS"
                or media_type not in {"VIDEO", "REELS"}
            ):
                raise PublisherError("instagram_publish_readback_mismatch")
        except Exception:
            return {
                "status": "failed_permanent",
                "platform": "instagram",
                "platform_media_id": media_id,
                "error_code": "instagram_publish_succeeded_readback_failed",
            }

        permalink = readback.get("permalink")
        safe_permalink = None
        if isinstance(permalink, str):
            parsed = urlsplit(permalink)
            if parsed.scheme == "https" and parsed.netloc and not parsed.username and not parsed.password:
                safe_permalink = permalink[:2048]
        return {
            "status": "completed",
            "platform": "instagram",
            "target_key": "instagram_reels_publish",
            "platform_media_id": media_id,
            "platform_post_url": safe_permalink,
            "plan": plan,
            "external_request_count": 3 + (attempt + 1),
        }
