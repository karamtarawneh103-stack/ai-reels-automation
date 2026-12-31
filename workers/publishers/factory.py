from __future__ import annotations

import re

from typing import Any, Callable, Mapping, Sequence
from uuid import UUID

from workers.meta_credentials import MetaCredentialError, load_meta_credentials
from workers.youtube_credentials import YouTubeCredentialError, load_youtube_credential
from .common import NoNetworkGraphApiClient, PublisherError
from .facebook_publisher import FacebookPublisher
from .instagram_publisher import InstagramPublisher
from .live_graph_client import LiveGraphApiClient
from .youtube_publisher import YouTubePublishError, YouTubePublisher


def _schedule_for_job(job: Mapping[str, Any], owner: str) -> Mapping[str, Any] | None:
    rows = job.get("_schedule_rows")
    if not isinstance(rows, (list, tuple)):
        return None
    target = str(job.get("target_key") or "")
    return next(
        (
            row for row in rows
            if isinstance(row, Mapping)
            and str(row.get("owner_user_id") or "") == owner
            and row.get("target_key") == target
        ),
        None,
    )


def build_publish_handlers(
    repository: Any,
    owner_user_id: str,
    *,
    credential_provider: Callable[[str], object] | None = None,
    allowed_owner_ids: Sequence[str] | None = None,
    graph_client: Any | None = None,
) -> dict[str, Callable[[dict], dict]]:
    """Build fail-closed publishers; real Graph access is selected per claimed job."""
    try:
        owner = str(UUID(str(owner_user_id)))
    except (TypeError, ValueError, AttributeError):
        raise PublisherError("invalid_owner_id") from None

    def get_credential(platform: str):
        if credential_provider is not None:
            return credential_provider(platform)
        try:
            credentials = load_meta_credentials(
                repository,
                owner,
                platforms=(platform,),
                required_platforms=(platform,),
                allowed_owner_ids=allowed_owner_ids,
            )
        except MetaCredentialError as error:
            retryable = error.error_code in {
                "credential_repository_error",
                "token_vault_unavailable",
            }
            raise PublisherError(error.error_code, retryable=retryable) from None
        return credentials.get(platform)

    def get_youtube_credential(expected_channel_id: str | None = None):
        try:
            return load_youtube_credential(
                repository,
                owner,
                expected_channel_id=expected_channel_id,
                allowed_owner_ids=allowed_owner_ids,
            )
        except YouTubeCredentialError as error:
            raise PublisherError(error.error_code, retryable=error.retryable) from None

    def build_handler(platform: str) -> Callable[[dict], dict]:
        target = "facebook_news_publish" if platform == "facebook" else "instagram_reels_publish"

        def handle(job: dict) -> dict:
            if not isinstance(job, Mapping) or job.get("target_key") != target:
                raise PublisherError("publish_target_mismatch")
            mode = job.get("execution_mode")
            if mode not in {"dry_run", "live"}:
                raise PublisherError("publish_execution_mode_invalid")

            credential = get_credential(platform)
            if mode == "dry_run":
                selected_graph = NoNetworkGraphApiClient()
            else:
                schedule = _schedule_for_job(job, owner)
                if (
                    not schedule
                    or schedule.get("enabled") is not True
                    or schedule.get("execution_mode") != "live"
                    or schedule.get("require_approval") is not True
                    or schedule.get("timezone") != "Asia/Amman"
                    or schedule.get("approval_mode", "manual") not in {"manual", "auto"}
                ):
                    raise PublisherError("live_schedule_gate_failed")
                if graph_client is not None:
                    if getattr(graph_client, "mock_only", True) is not False:
                        raise PublisherError("live_graph_client_required")
                    selected_graph = graph_client
                else:
                    token = getattr(credential, "access_token", None)
                    selected_graph = LiveGraphApiClient(token)

            if platform == "facebook":
                media_loader = getattr(repository, "download_media_asset", None)
                publisher = FacebookPublisher(
                    lambda: credential,
                    graph_client=selected_graph,
                    execution_mode=str(mode),
                    media_loader=(
                        lambda owner_id, asset_id: media_loader(owner_id, asset_id)
                        if callable(media_loader)
                        else (_ for _ in ()).throw(PublisherError("facebook_media_loader_unavailable"))
                    ),
                )
            else:
                signed_url = getattr(repository, "create_signed_media_url", None)
                publisher = InstagramPublisher(
                    lambda: credential,
                    graph_client=selected_graph,
                    execution_mode=str(mode),
                    media_url_provider=(
                        lambda owner_id, asset_id: signed_url(owner_id, asset_id, expires_in=900)
                        if callable(signed_url)
                        else (_ for _ in ()).throw(PublisherError("instagram_signed_media_url_unavailable"))
                    ),
                )
            return publisher.handle(job, owner)

        return handle

    def build_youtube_handler() -> Callable[[dict], dict]:
        import asyncio

        def handle_youtube(job: dict) -> dict:
            if not isinstance(job, Mapping) or job.get("target_key") != "youtube_video_publish":
                raise PublisherError("publish_target_mismatch")
            mode = str(job.get("execution_mode") or "dry_run")
            if mode not in {"dry_run", "live"}:
                raise PublisherError("publish_execution_mode_invalid")
            if mode == "live":
                schedule = _schedule_for_job(job, owner)
                if (
                    not schedule
                    or schedule.get("enabled") is not True
                    or schedule.get("execution_mode") != "live"
                    or schedule.get("require_approval") is not True
                    or schedule.get("timezone") != "Asia/Amman"
                ):
                    raise PublisherError("live_schedule_gate_failed")
            payload = job.get("payload") or {}
            payload_map = payload if isinstance(payload, Mapping) else {}
            variants = payload_map.get("variants") if isinstance(payload_map.get("variants"), Mapping) else {}
            yt_variant = variants.get("youtube") if isinstance(variants.get("youtube"), Mapping) else {}
            target_channel_id = (
                job.get("youtube_channel_id")
                or job.get("external_account_id")
                or payload_map.get("youtube_channel_id")
                or yt_variant.get("youtube_channel_id")
            )
            # The selected channel is checked before any media is fetched, so a job
            # without a connected channel fails without downloading the file.
            credential = get_youtube_credential(target_channel_id) if mode == "live" else None

            video_bytes = job.get("video_bytes")
            mime_type = str(job.get("mime_type") or "video/mp4")
            if mode == "live" and not video_bytes:
                media_asset_id = job.get("media_asset_id") or payload_map.get("media_asset_id")
                media_loader = getattr(repository, "download_media_asset", None)
                if media_asset_id and callable(media_loader):
                    media_item = media_loader(owner, str(media_asset_id))
                    content = media_item.get("content") if isinstance(media_item, Mapping) else None
                    if not isinstance(content, bytes) or not content:
                        raise PublisherError("youtube_media_download_invalid")
                    video_bytes = content
                    loaded_mime = media_item.get("mime_type")
                    if isinstance(loaded_mime, str) and loaded_mime.strip():
                        mime_type = loaded_mime.strip()

            token = getattr(credential, "access_token", "") if credential is not None else ""
            publisher = YouTubePublisher(lambda: str(token or ""), execution_mode=mode)
            user_confirmed = bool(job.get("user_confirmed", False) or job.get("approval_id"))
            try:
                raw_result = asyncio.run(
                    publisher.publish_video(
                        payload=payload,
                        video_bytes=video_bytes,
                        mime_type=mime_type,
                        existing_external_id=job.get("existing_external_id"),
                        user_confirmed=user_confirmed,
                    )
                )
            except YouTubePublishError as error:
                normalized_code = re.sub(r"(?<!^)(?=[A-Z])", "_", str(error.error_code or "")).lower()
                raise PublisherError(normalized_code or "youtube_publish_error", retryable=error.retryable) from None
            if not isinstance(raw_result, Mapping):
                return raw_result
            normalized = dict(raw_result)
            if normalized.get("status") in {"uploaded", "already_published"}:
                normalized["status"] = "completed"
            if normalized.get("external_id") and not normalized.get("platform_media_id"):
                normalized["platform_media_id"] = normalized["external_id"]
            if normalized.get("url") and not normalized.get("platform_post_url"):
                normalized["platform_post_url"] = normalized["url"]
            return normalized

        return handle_youtube

    return {
        "facebook_news_publish": build_handler("facebook"),
        "instagram_reels_publish": build_handler("instagram"),
        "youtube_video_publish": build_youtube_handler(),
    }
