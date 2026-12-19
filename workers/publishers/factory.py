from __future__ import annotations

from typing import Any, Callable, Sequence
from uuid import UUID

from workers.meta_credentials import MetaCredentialError, load_meta_credentials
from .common import NoNetworkGraphApiClient, PublisherError
from .facebook_publisher import FacebookPublisher
from .instagram_publisher import InstagramPublisher


def build_publish_handlers(
    repository: Any,
    owner_user_id: str,
    *,
    credential_provider: Callable[[str], object] | None = None,
    allowed_owner_ids: Sequence[str] | None = None,
    graph_client: Any | None = None,
) -> dict[str, Callable[[dict], dict]]:
    """Build Facebook/Instagram DRY_RUN handlers; no live client is supplied."""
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

    safe_graph_client = graph_client if graph_client is not None else NoNetworkGraphApiClient()
    facebook = FacebookPublisher(
        lambda: get_credential("facebook"),
        graph_client=safe_graph_client,
        execution_mode="dry_run",
    )
    instagram = InstagramPublisher(
        lambda: get_credential("instagram"),
        graph_client=safe_graph_client,
        execution_mode="dry_run",
    )
    return {
        "facebook_news_publish": lambda job: facebook.handle(job, owner),
        "instagram_reels_publish": lambda job: instagram.handle(job, owner),
    }
