from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol
from uuid import UUID

from control_api.studio_models import StudioPostPayload


_ERROR_CODE = re.compile(r"^[a-z0-9_.:-]{1,64}$")
_ALLOWED_PLATFORMS = frozenset({"facebook", "instagram"})
_TARGET_BY_PLATFORM = {
    "facebook": "facebook_news_publish",
    "instagram": "instagram_reels_publish",
}
EXPECTED_FACEBOOK_PAGE_ID = "1626432154290530"


class PublisherError(RuntimeError):
    def __init__(self, error_code: str, *, retryable: bool = False) -> None:
        safe_code = error_code if isinstance(error_code, str) and _ERROR_CODE.fullmatch(error_code) else "publisher_error"
        self.error_code = safe_code
        self.retryable = bool(retryable)
        super().__init__(safe_code)


class GraphApiError(PublisherError):
    def __init__(self, status_code: int) -> None:
        self.status_code = int(status_code)
        if 400 <= self.status_code < 500:
            super().__init__(f"meta_http_{self.status_code}", retryable=False)
        elif 500 <= self.status_code < 600:
            super().__init__(f"meta_http_{self.status_code}", retryable=True)
        else:
            super().__init__("meta_http_error", retryable=False)


class GraphApiClient(Protocol):
    mock_only: bool

    def request(
        self,
        method: str,
        path: str,
        params: Mapping[str, object],
    ) -> Mapping[str, object]: ...


class NoNetworkGraphApiClient:
    """Default Wave 3C client; every operation is a local fail-closed stub."""

    mock_only = True

    def _disabled(self, *_args: Any, **_kwargs: Any) -> Mapping[str, object]:
        raise PublisherError("live_execution_disabled", retryable=False)

    request = _disabled
    create_facebook_post = _disabled
    create_facebook_comment = _disabled
    read_facebook_post = _disabled
    create_instagram_reel_container = _disabled
    get_instagram_container_status = _disabled
    publish_instagram_reel_container = _disabled
    read_instagram_media = _disabled


def _same_instant(left: object, right: object) -> bool:
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        a = datetime.fromisoformat(left.replace("Z", "+00:00"))
        b = datetime.fromisoformat(right.replace("Z", "+00:00"))
        if a.tzinfo is None or b.tzinfo is None:
            return False
        return a.astimezone(timezone.utc) == b.astimezone(timezone.utc)
    except ValueError:
        return False


def validate_publish_snapshot(
    job: Mapping[str, Any],
    owner_user_id: str,
    platform: str,
) -> dict[str, Any]:
    if platform not in _ALLOWED_PLATFORMS:
        raise PublisherError("unsupported_platform")
    try:
        owner = str(UUID(str(owner_user_id)))
        job_owner = str(UUID(str(job.get("owner_user_id") or "")))
    except (ValueError, TypeError, AttributeError):
        raise PublisherError("invalid_owner_id") from None
    if job_owner != owner:
        raise PublisherError("owner_mismatch")
    if job.get("status") != "publishing":
        raise PublisherError("publish_job_not_started")

    expected_target = _TARGET_BY_PLATFORM[platform]
    if job.get("target_key") != expected_target or job.get("platform") != platform:
        raise PublisherError("publish_target_mismatch")
    if job.get("execution_mode") != "dry_run":
        raise PublisherError("live_execution_disabled")

    payload = job.get("payload")
    if not isinstance(payload, dict):
        raise PublisherError("publish_snapshot_missing")
    if type(payload.get("schema_version")) is not int or payload.get("schema_version") != 1:
        raise PublisherError("publish_snapshot_version_invalid")
    if payload.get("snapshot_source") != "studio_approval":
        raise PublisherError("publish_snapshot_source_invalid")
    if payload.get("execution_mode") != "dry_run":
        raise PublisherError("live_execution_disabled")
    if payload.get("platform") != platform or payload.get("target_key") != expected_target:
        raise PublisherError("publish_snapshot_target_mismatch")

    approval_id = payload.get("approval_id")
    draft_id = payload.get("draft_id")
    preflight_key = payload.get("preflight_idempotency_key")
    try:
        approval_id = str(UUID(str(approval_id)))
    except (ValueError, TypeError, AttributeError):
        raise PublisherError("publish_snapshot_identity_invalid") from None
    if not isinstance(draft_id, str) or not draft_id.strip() or len(draft_id) > 128:
        raise PublisherError("publish_snapshot_identity_invalid")
    if not isinstance(preflight_key, str) or not re.fullmatch(r"[0-9a-f]{64}", preflight_key):
        raise PublisherError("publish_snapshot_preflight_key_invalid")
    fingerprint = payload.get("payload_fingerprint")
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise PublisherError("publish_snapshot_fingerprint_invalid")

    if str(job.get("approval_id") or "") != approval_id:
        raise PublisherError("publish_snapshot_approval_mismatch")
    if str(job.get("draft_id") or "") != draft_id:
        raise PublisherError("publish_snapshot_draft_mismatch")
    if str(job.get("payload_fingerprint") or "") != fingerprint:
        raise PublisherError("publish_snapshot_fingerprint_mismatch")
    media_asset_id = payload.get("media_asset_id")
    if media_asset_id not in (None, ""):
        try:
            media_asset_id = str(UUID(str(media_asset_id)))
        except (ValueError, TypeError, AttributeError):
            raise PublisherError("publish_snapshot_asset_invalid") from None
    else:
        media_asset_id = None
    if str(job.get("media_asset_id") or "") != str(media_asset_id or ""):
        raise PublisherError("publish_snapshot_asset_mismatch")
    if not _same_instant(job.get("scheduled_for"), payload.get("scheduled_for")):
        raise PublisherError("publish_snapshot_schedule_mismatch")

    draft_snapshot = payload.get("draft_snapshot")
    if not isinstance(draft_snapshot, dict):
        raise PublisherError("publish_draft_snapshot_missing")
    try:
        validated_draft = StudioPostPayload.model_validate(draft_snapshot)
    except Exception:
        raise PublisherError("publish_draft_snapshot_invalid") from None
    if platform not in [item.value for item in validated_draft.target_platforms]:
        raise PublisherError("publish_draft_target_mismatch")
    if not _same_instant(
        draft_snapshot.get("scheduled_for"),
        payload.get("scheduled_for"),
    ):
        raise PublisherError("publish_draft_schedule_mismatch")
    media = draft_snapshot.get("media")
    if not isinstance(media, dict):
        raise PublisherError("publish_media_snapshot_invalid")
    if str(media.get("asset_id") or "") != str(media_asset_id or ""):
        raise PublisherError("publish_media_asset_mismatch")
    variants = draft_snapshot.get("variants")
    if not isinstance(variants, dict) or not isinstance(variants.get(platform), dict):
        raise PublisherError("publish_variant_missing")
    return {
        "platform": platform,
        "target_key": expected_target,
        "approval_id": approval_id,
        "draft_id": draft_id,
        "payload_fingerprint": fingerprint,
        "preflight_idempotency_key": preflight_key,
        "scheduled_for": payload["scheduled_for"],
        "media_asset_id": media_asset_id,
        "draft_snapshot": draft_snapshot,
        "variant": variants[platform],
        "media": media,
    }


def classify_graph_error(error: BaseException) -> tuple[str, str]:
    if isinstance(error, PublisherError):
        return (
            "failed_retryable" if error.retryable else "failed_permanent",
            error.error_code,
        )
    if isinstance(error, (TimeoutError, ConnectionError)):
        return "failed_retryable", "meta_network_error"
    return "failed_retryable", "meta_transport_error"


def _contains_credential_field(value: object) -> bool:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            name = str(key).strip().lower().replace("-", "_")
            if any(part in name for part in ("token", "authorization", "secret", "password")):
                return True
            if _contains_credential_field(nested):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_credential_field(item) for item in value)
    return False


def _safe_graph_params(params: Mapping[str, object]) -> dict[str, object]:
    if _contains_credential_field(params):
        raise PublisherError("graph_credential_parameter_blocked")
    return dict(params)


def run_mock_graph_workflow(
    client: GraphApiClient,
    platform: str,
    plan: Mapping[str, object],
    *,
    max_poll_attempts: int = 5,
) -> dict[str, object]:
    """Exercise future Graph API request sequences only through an explicit fake."""
    if getattr(client, "mock_only", False) is not True:
        raise PublisherError("mock_graph_client_required")
    if platform not in _ALLOWED_PLATFORMS:
        raise PublisherError("unsupported_platform")
    if _contains_credential_field(plan):
        raise PublisherError("graph_credential_parameter_blocked")
    expected_target = _TARGET_BY_PLATFORM[platform]
    if plan.get("target_key") != expected_target or plan.get("platform") != platform:
        raise PublisherError("mock_plan_target_mismatch")
    if platform == "facebook" and plan.get("page_id") != EXPECTED_FACEBOOK_PAGE_ID:
        raise PublisherError("facebook_page_mismatch")
    if platform == "instagram" and plan.get("container_type") != "REELS":
        raise PublisherError("instagram_container_type_invalid")
    if type(max_poll_attempts) is not int or not 1 <= max_poll_attempts <= 5:
        raise PublisherError("invalid_poll_limit")
    try:
        if platform == "facebook":
            page_id = str(plan.get("page_id") or "")
            if not page_id:
                raise PublisherError("facebook_page_missing")
            post_type = str(plan.get("post_type") or "text").lower()
            path = f"/{page_id}/photos" if post_type == "photo" else f"/{page_id}/videos" if post_type in {"video", "reel"} else f"/{page_id}/feed"
            created = client.request("POST", path, _safe_graph_params(plan))
            post_id = created.get("id") if isinstance(created, Mapping) else None
            if not isinstance(post_id, str) or not post_id:
                raise GraphApiError(500)
            # Once the primary post exists, never retry its follow-up steps.
            try:
                if plan.get("first_comment_required") is True:
                    comment = {"message": str(plan.get("first_comment_text") or "")}
                    client.request("POST", f"/{post_id}/comments", _safe_graph_params(comment))
                readback = client.request("GET", f"/{post_id}", {"fields": "id,message,permalink_url"})
                if (
                    not isinstance(readback, Mapping)
                    or str(readback.get("id") or "") != post_id
                    or (
                        readback.get("page_id") is not None
                        and str(readback.get("page_id")) != EXPECTED_FACEBOOK_PAGE_ID
                    )
                ):
                    raise GraphApiError(404)
            except Exception:
                return {
                    "status": "failed_permanent",
                    "platform": platform,
                    "error_code": "facebook_post_created_followup_failed",
                }
            return {"status": "mock_verified", "platform": platform, "verified": True}

        account_id = str(plan.get("instagram_account_id") or "")
        if not account_id:
            raise PublisherError("instagram_account_missing")
        container = client.request(
            "POST",
            f"/{account_id}/media",
            _safe_graph_params({
                "media_type": "REELS",
                "video_url": plan.get("video_url"),
                "caption": plan.get("caption"),
            }),
        )
        container_id = container.get("id") if isinstance(container, Mapping) else None
        if not isinstance(container_id, str) or not container_id:
            raise GraphApiError(500)
        finished = False
        for _ in range(max_poll_attempts):
            state = client.request("GET", f"/{container_id}", {"fields": "status_code"})
            state_name = str(state.get("status_code") or "").upper() if isinstance(state, Mapping) else ""
            if state_name == "FINISHED":
                finished = True
                break
            if state_name in {"ERROR", "EXPIRED"}:
                raise GraphApiError(400)
        if not finished:
            raise TimeoutError("container_processing_timeout")
        published = client.request(
            "POST",
            f"/{account_id}/media_publish",
            {"creation_id": container_id},
        )
        media_id = published.get("id") if isinstance(published, Mapping) else None
        if not isinstance(media_id, str) or not media_id:
            raise GraphApiError(500)
        # A successful publish followed by a failed read-back is non-retryable.
        try:
            readback = client.request(
                "GET",
                f"/{media_id}",
                {"fields": "id,media_type,media_product_type,permalink"},
            )
            if (
                not isinstance(readback, Mapping)
                or str(readback.get("id") or "") != media_id
                or (
                    readback.get("media_product_type") is not None
                    and str(readback.get("media_product_type")).upper() != "REELS"
                )
                or (
                    readback.get("media_type") is not None
                    and str(readback.get("media_type")).upper() not in {"VIDEO", "REELS"}
                )
            ):
                raise GraphApiError(404)
        except Exception:
            return {
                "status": "failed_permanent",
                "platform": platform,
                "error_code": "instagram_publish_succeeded_readback_failed",
            }
        return {"status": "mock_verified", "platform": platform, "verified": True}
    except Exception as error:
        status, error_code = classify_graph_error(error)
        return {"status": status, "platform": platform, "error_code": error_code}
