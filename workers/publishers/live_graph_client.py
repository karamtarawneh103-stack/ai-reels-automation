from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx

from .common import GraphApiError, PublisherError


GRAPH_API_VERSION = "v27.0"
_GRAPH_BASE = "https://graph.facebook.com"


class LiveGraphApiClient:
    """Explicit, single-attempt HTTPS Graph API client; credentials stay in headers."""

    mock_only = False

    def __init__(
        self,
        access_token: str,
        *,
        version: str = GRAPH_API_VERSION,
        timeout: float = 45.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not isinstance(access_token, str) or not access_token.strip():
            raise PublisherError("meta_access_token_missing", retryable=False)
        if version != GRAPH_API_VERSION:
            raise PublisherError("meta_graph_version_not_allowed", retryable=False)
        if not 5 <= float(timeout) <= 90:
            raise PublisherError("meta_http_timeout_invalid", retryable=False)
        self.__access_token = access_token
        self.__version = version
        self.__timeout = float(timeout)
        self.__transport = transport

    def __repr__(self) -> str:
        return f"<LiveGraphApiClient version={self.__version!r} access_token=[REDACTED]>"

    @staticmethod
    def _validate_path_and_params(path: str, params: Mapping[str, object]) -> None:
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
            raise PublisherError("meta_graph_path_invalid", retryable=False)
        parsed_path = urlsplit(path)
        if parsed_path.scheme or parsed_path.netloc or parsed_path.query or parsed_path.fragment:
            raise PublisherError("meta_graph_path_invalid", retryable=False)
        if not isinstance(params, Mapping):
            raise PublisherError("meta_graph_params_invalid", retryable=False)
        if any(
            any(part in str(key).strip().lower().replace("-", "_") for part in
                ("access_token", "authorization", "secret", "password"))
            for key in params
        ):
            raise PublisherError("meta_graph_credential_parameter_blocked", retryable=False)

    def request(
        self,
        method: str,
        path: str,
        params: Mapping[str, object],
    ) -> Mapping[str, object]:
        verb = str(method).upper()
        if verb not in {"GET", "POST"}:
            raise PublisherError("meta_http_method_blocked", retryable=False)
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
            raise PublisherError("meta_graph_path_invalid", retryable=False)
        parsed_path = urlsplit(path)
        if parsed_path.scheme or parsed_path.netloc or parsed_path.query or parsed_path.fragment:
            raise PublisherError("meta_graph_path_invalid", retryable=False)
        if not isinstance(params, Mapping):
            raise PublisherError("meta_graph_params_invalid", retryable=False)
        if any(
            any(part in str(key).strip().lower().replace("-", "_") for part in
                ("access_token", "authorization", "secret", "password"))
            for key in params
        ):
            raise PublisherError("meta_graph_credential_parameter_blocked", retryable=False)

        url = f"{_GRAPH_BASE}/{self.__version}{path}"
        headers = {
            "Authorization": f"Bearer {self.__access_token}",
            "Accept": "application/json",
        }
        try:
            with httpx.Client(
                timeout=httpx.Timeout(self.__timeout, connect=10.0),
                follow_redirects=False,
                transport=self.__transport,
            ) as client:
                response = client.request(
                    verb,
                    url,
                    headers=headers,
                    params=dict(params) if verb == "GET" else None,
                    data=dict(params) if verb == "POST" else None,
                )
        except (httpx.TimeoutException, TimeoutError):
            if verb == "POST":
                raise PublisherError("meta_publish_result_unknown", uncertain=True) from None
            raise PublisherError("meta_network_timeout", retryable=True) from None
        except httpx.TransportError:
            if verb == "POST":
                raise PublisherError("meta_publish_result_unknown", uncertain=True) from None
            raise PublisherError("meta_network_error", retryable=True) from None
        if response.is_redirect:
            raise PublisherError("meta_redirect_blocked", retryable=False)
        if not response.is_success:
            raise GraphApiError(response.status_code, operation=verb)
        try:
            data: Any = response.json()
        except ValueError:
            if verb == "POST":
                raise PublisherError("meta_publish_result_unknown", uncertain=True) from None
            raise PublisherError("meta_response_invalid_json", retryable=False) from None
        if not isinstance(data, Mapping):
            if verb == "POST":
                raise PublisherError("meta_publish_result_unknown", uncertain=True)
            raise PublisherError("meta_response_invalid_shape", retryable=False)
        if isinstance(data.get("error"), Mapping):
            error = data["error"]
            code = error.get("code")
            try:
                numeric_code = int(code)
            except (TypeError, ValueError):
                numeric_code = 400
            # Quota/permission/client errors are deliberately non-retryable.
            raise GraphApiError(400 if numeric_code else 400)
        return dict(data)

    def upload_file(
        self,
        path: str,
        params: Mapping[str, object],
        *,
        file_field: str,
        filename: str,
        content: bytes,
        mime_type: str,
    ) -> Mapping[str, object]:
        if not isinstance(content, bytes) or not content or len(content) > 50 * 1024 * 1024:
            raise PublisherError("facebook_media_payload_invalid", retryable=False)
        if file_field != "source" or not filename or "/" in filename or "\\" in filename:
            raise PublisherError("facebook_media_upload_descriptor_invalid", retryable=False)
        if mime_type not in {"image/jpeg", "image/png", "video/mp4", "video/quicktime"}:
            raise PublisherError("facebook_media_mime_unsupported", retryable=False)
        self._validate_path_and_params(path, params)
        url = f"{_GRAPH_BASE}/{self.__version}{path}"
        headers = {
            "Authorization": f"Bearer {self.__access_token}",
            "Accept": "application/json",
        }
        try:
            with httpx.Client(
                timeout=httpx.Timeout(self.__timeout, connect=10.0),
                follow_redirects=False,
                transport=self.__transport,
            ) as client:
                response = client.post(
                    url,
                    headers=headers,
                    data=dict(params),
                    files={file_field: (filename, content, mime_type)},
                )
        except (httpx.TimeoutException, TimeoutError):
            raise PublisherError("meta_publish_result_unknown", uncertain=True) from None
        except httpx.TransportError:
            raise PublisherError("meta_publish_result_unknown", uncertain=True) from None
        if response.is_redirect:
            raise PublisherError("meta_redirect_blocked", retryable=False)
        if not response.is_success:
            raise GraphApiError(response.status_code, operation="POST")
        try:
            data: Any = response.json()
        except ValueError:
            raise PublisherError("meta_publish_result_unknown", uncertain=True) from None
        if not isinstance(data, Mapping):
            raise PublisherError("meta_publish_result_unknown", uncertain=True)
        if isinstance(data.get("error"), Mapping):
            raise GraphApiError(400)
        return dict(data)

    def __str__(self) -> str:
        return repr(self)


__all__ = ["GRAPH_API_VERSION", "LiveGraphApiClient"]
