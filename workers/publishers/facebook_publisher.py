from __future__ import annotations

from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from workers.meta_credentials import MetaCredential
from .common import (
    NoNetworkGraphApiClient,
    PublisherError,
    classify_graph_error,
    validate_publish_snapshot,
)

_REQUIRED_SCOPES = frozenset({
    "pages_manage_posts",
    "pages_manage_engagement",
    "pages_read_engagement",
    "pages_show_list",
})


class FacebookPublisher:
    def __init__(
        self,
        credential_provider: Callable[[], MetaCredential],
        *,
        graph_client: Any | None = None,
        execution_mode: str = "dry_run",
        media_loader: Callable[[str, str], Mapping[str, object]] | None = None,
    ) -> None:
        self._credential_provider = credential_provider
        self._execution_mode = execution_mode
        self._media_loader = media_loader
        self._graph_client = graph_client if graph_client is not None else NoNetworkGraphApiClient()
        if execution_mode == "dry_run" and getattr(self._graph_client, "mock_only", False) is not True:
            raise PublisherError("mock_graph_client_required")
        if execution_mode == "live" and getattr(self._graph_client, "mock_only", True) is not False:
            raise PublisherError("live_graph_client_required")
        if execution_mode not in {"dry_run", "live"}:
            raise PublisherError("publish_execution_mode_invalid")

    def handle(self, job: Mapping[str, Any], owner_user_id: str) -> dict[str, object]:
        if self._execution_mode != job.get("execution_mode"):
            raise PublisherError("publish_execution_mode_mismatch")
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
            expected_media_type = "image" if post_type == "photo" else "video"
            expected_mime = {"image/jpeg", "image/png"} if post_type == "photo" else {"video/mp4", "video/quicktime"}
            if (
                not snapshot["media_asset_id"]
                or media.get("media_type") != expected_media_type
                or media.get("mime_type") not in expected_mime
            ):
                raise PublisherError("facebook_media_type_mismatch")

        credential = self._credential_provider()
        if not isinstance(credential, MetaCredential) or credential.platform != "facebook":
            raise PublisherError("facebook_credential_invalid")
        page_id = str(credential.external_account_id or "").strip()
        if not page_id:
            raise PublisherError("facebook_page_id_required")
        expected_page_id = str(variant.get("facebook_page_id") or "").strip()
        if expected_page_id and page_id != expected_page_id:
            raise PublisherError("facebook_page_mismatch")
        required_scopes = (
            _REQUIRED_SCOPES
            if self._execution_mode == "live"
            else frozenset({"pages_manage_posts", "pages_manage_engagement"})
        )
        if not credential.access_token or not required_scopes.issubset(credential.granted_scopes):
            raise PublisherError("facebook_publish_permission_missing")

        plan = {
            "platform": "facebook",
            "target_key": "facebook_news_publish",
            "page_id": page_id,
            "post_type": post_type,
            "message_char_count": len(message),
            "link_url_present": isinstance(link_url, str) and bool(link_url.strip()),
            "media_asset_id": snapshot["media_asset_id"],
            "first_comment_required": isinstance(first_comment, str) and bool(first_comment.strip()),
            "first_comment_char_count": len(first_comment) if isinstance(first_comment, str) else 0,
            "verify_after_publish": True,
            "external_request_count": 0,
            "execution_mode": self._execution_mode,
            "approval_id": snapshot["approval_id"],
            "payload_fingerprint": snapshot["payload_fingerprint"],
        }
        if self._execution_mode == "dry_run":
            return {
                "status": "dry_run_completed",
                "platform": "facebook",
                "target_key": "facebook_news_publish",
                "plan": plan,
                "external_request_count": 0,
            }

        try:
            identity = self._graph_client.request("GET", f"/{page_id}", {"fields": "id,name"})
        except Exception:
            raise PublisherError("facebook_token_identity_mismatch") from None
        if not isinstance(identity, Mapping) or str(identity.get("id") or "") != page_id:
            raise PublisherError("facebook_token_identity_mismatch")

        params: dict[str, object] = {"published": "true"}
        if post_type == "text":
            params["message"] = message
            if link_url:
                params["link"] = str(link_url)
            edge = f"/{page_id}/feed"
            create_request = lambda: self._graph_client.request("POST", edge, params)
        else:
            if self._media_loader is None:
                raise PublisherError("facebook_media_loader_unavailable")
            media_item = self._media_loader(owner_user_id, str(snapshot["media_asset_id"]))
            content = media_item.get("content")
            filename = media_item.get("filename")
            mime_type = media_item.get("mime_type")
            if (
                not isinstance(content, bytes)
                or not isinstance(filename, str)
                or not isinstance(mime_type, str)
                or mime_type not in expected_mime
            ):
                raise PublisherError("facebook_media_download_invalid")
            params["message" if post_type == "photo" else "description"] = message
            edge = f"/{page_id}/{'photos' if post_type == 'photo' else 'videos'}"
            upload = getattr(self._graph_client, "upload_file", None)
            if not callable(upload):
                raise PublisherError("facebook_media_upload_unavailable")
            create_request = lambda: upload(
                edge,
                params,
                file_field="source",
                filename=filename,
                content=content,
                mime_type=mime_type,
            )

        try:
            created = create_request()
        except PublisherError as error:
            if error.error_code == "meta_publish_result_unknown":
                return {
                    "status": "uncertain",
                    "platform": "facebook",
                    "error_code": "facebook_publish_result_unknown",
                }
            status, code = classify_graph_error(error)
            return {"status": status, "platform": "facebook", "error_code": code}
        except Exception as error:
            status, code = classify_graph_error(error)
            if status == "failed_retryable":
                return {
                    "status": "uncertain",
                    "platform": "facebook",
                    "error_code": "facebook_publish_result_unknown",
                }
            return {"status": status, "platform": "facebook", "error_code": code}

        post_id = created.get("id") if isinstance(created, Mapping) else None
        if not isinstance(post_id, str) or not post_id.strip() or len(post_id) > 256:
            return {
                "status": "uncertain",
                "platform": "facebook",
                "error_code": "facebook_publish_id_missing",
            }

        try:
            if first_comment:
                self._graph_client.request(
                    "POST",
                    f"/{post_id}/comments",
                    {"message": str(first_comment)},
                )
            readback = self._graph_client.request(
                "GET",
                f"/{post_id}",
                {"fields": "id,permalink_url,from"},
            )
            if (
                not isinstance(readback, Mapping)
                or str(readback.get("id") or "") != post_id
                or (
                    isinstance(readback.get("from"), Mapping)
                    and str(readback["from"].get("id") or "") != page_id
                )
            ):
                raise PublisherError("facebook_post_readback_mismatch")
        except Exception:
            return {
                "status": "failed_permanent",
                "platform": "facebook",
                "platform_media_id": post_id,
                "error_code": "facebook_post_created_followup_failed",
            }

        permalink = readback.get("permalink_url")
        safe_permalink = None
        if isinstance(permalink, str):
            parsed = urlsplit(permalink)
            if parsed.scheme == "https" and parsed.netloc and not parsed.username and not parsed.password:
                safe_permalink = permalink[:2048]
        return {
            "status": "completed",
            "platform": "facebook",
            "target_key": "facebook_news_publish",
            "platform_media_id": post_id,
            "platform_post_url": safe_permalink,
            "plan": plan,
            "external_request_count": 2 + (1 if first_comment else 0),
        }
