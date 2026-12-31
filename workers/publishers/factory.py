from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence
from uuid import UUID

from workers.meta_credentials import MetaCredentialError, load_meta_credentials
from workers.youtube_credentials import YouTubeCredentialError, load_youtube_credential
from .common import NoNetworkGraphApiClient, PublisherError
from .facebook_publisher import FacebookPublisher
from .instagram_publisher import InstagramPublisher
from .live_graph_client import LiveGraphApiClient
from .youtube_publisher import YouTubePublisher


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

    def _extract_expected_meta_account_id(job: Mapping[str, Any], platform: str) -> str | None:
        field_name = "facebook_page_id" if platform == "facebook" else "instagram_account_id"
        direct = str(job.get(field_name) or "").strip()
        if direct:
            return direct
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            snapshot = job.get("payload_snapshot")
            payload = snapshot if isinstance(snapshot, Mapping) else {}
        draft_snapshot = payload.get("draft_snapshot") if isinstance(payload, Mapping) else None
        variants = (
            draft_snapshot.get("variants")
            if isinstance(draft_snapshot, Mapping) and isinstance(draft_snapshot.get("variants"), Mapping)
            else (payload.get("variants") if isinstance(payload, Mapping) else None)
        )
        variant = variants.get(platform) if isinstance(variants, Mapping) else None
        if isinstance(variant, Mapping):
            val = str(variant.get(field_name) or "").strip()
            if val:
                return val
        return None

    def get_credential(platform: str, expected_account_id: str | None = None):
        if credential_provider is not None:
            return credential_provider(platform)
        try:
            expected_map = {platform: expected_account_id} if expected_account_id else None
            credentials = load_meta_credentials(
                repository,
                owner,
                platforms=(platform,),
                required_platforms=(platform,),
                expected_account_ids=expected_map,
                allowed_owner_ids=allowed_owner_ids,
            )
        except MetaCredentialError as error:
            retryable = error.error_code in {
                "credential_repository_error",
                "token_vault_unavailable",
            }
            raise PublisherError(error.error_code, retryable=retryable) from None
        return credentials.get(platform)

    def get_youtube_credential():
        try:
            return load_youtube_credential(
                repository, owner, allowed_owner_ids=allowed_owner_ids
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

            expected_account_id = _extract_expected_meta_account_id(job, platform)
            credential = get_credential(platform, expected_account_id=expected_account_id)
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
            credential = get_youtube_credential() if mode == "live" else None
            token = getattr(credential, "access_token", "") if credential is not None else ""
            publisher = YouTubePublisher(lambda: str(token or ""), execution_mode=mode)
            return asyncio.run(
                publisher.publish_video(
                    payload=job.get("payload") or {},
                    video_bytes=job.get("video_bytes"),
                    mime_type=str(job.get("mime_type") or "video/mp4"),
                    existing_external_id=job.get("existing_external_id"),
                    user_confirmed=bool(job.get("user_confirmed", False)),
                )
            )

        return handle_youtube

    return {
        "facebook_news_publish": build_handler("facebook"),
        "instagram_reels_publish": build_handler("instagram"),
        "youtube_video_publish": build_youtube_handler(),
    }
