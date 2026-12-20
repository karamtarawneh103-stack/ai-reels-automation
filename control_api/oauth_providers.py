"""Provider-specific OAuth authorization and server-side code exchange.

This module does not persist credentials. Callers must consume the one-time
OAuth state before exchanging a code, then encrypt tokens with TokenVault.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from .oauth_state import validate_redirect_uri

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
META_TOKEN_URL = "https://graph.facebook.com/{version}/oauth/access_token"
META_DIALOG_URL = "https://www.facebook.com/{version}/dialog/oauth"

PROVIDER_SCOPES = {
    "youtube": (
        "https://www.googleapis.com/auth/youtube.readonly",
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/yt-analytics.readonly",
    ),
    "facebook": (
        "pages_show_list",
        "pages_read_engagement",
        "pages_manage_posts",
        "pages_manage_engagement",
        "read_insights",
    ),
    "instagram": (
        "pages_show_list",
        "pages_read_engagement",
        "instagram_basic",
        "instagram_manage_insights",
    ),
}


@dataclass(frozen=True)
class OAuthProviderConfig:
    platform: str
    client_id: str
    client_secret: str
    redirect_uri: str
    graph_version: str | None = None
    config_id: str | None = None


def load_provider_config(platform: str, environ: dict[str, str] | None = None) -> OAuthProviderConfig:
    """Load only server-side provider settings; fail closed if incomplete."""
    env = os.environ if environ is None else environ
    if platform == "youtube":
        client_id_name = "GOOGLE_OAUTH_CLIENT_ID"
        client_secret_name = "GOOGLE_OAUTH_CLIENT_SECRET"
        redirect_name = "GOOGLE_OAUTH_REDIRECT_URI"
        graph_version = None
    elif platform == "facebook":
        # Facebook Pages use the dedicated Nashmi Online Publisher app.
        # Never fall back to the Instagram app credentials.
        client_id_name = "META_FACEBOOK_OAUTH_CLIENT_ID"
        client_secret_name = "META_FACEBOOK_OAUTH_CLIENT_SECRET"
        redirect_name = "META_FACEBOOK_OAUTH_REDIRECT_URI"
        graph_version = env.get("META_GRAPH_VERSION", "").strip()
    elif platform == "instagram":
        # Instagram remains on the existing AI Reels Publisher app.
        client_id_name = "META_OAUTH_CLIENT_ID"
        client_secret_name = "META_OAUTH_CLIENT_SECRET"
        redirect_name = "META_INSTAGRAM_OAUTH_REDIRECT_URI"
        graph_version = env.get("META_GRAPH_VERSION", "").strip()
    else:
        raise ValueError("Unsupported OAuth platform.")

    if platform in {"facebook", "instagram"}:
        if not graph_version or not __import__("re").fullmatch(r"v\d+\.\d+", graph_version):
            raise RuntimeError("Meta OAuth API version is not configured.")

    client_id = env.get(client_id_name, "").strip()
    client_secret = env.get(client_secret_name, "").strip()
    redirect_uri = env.get(redirect_name, "").strip()
    if not client_id or not client_secret or not redirect_uri:
        raise RuntimeError(f"{platform.title()} OAuth is not configured.")
    try:
        validate_redirect_uri(redirect_uri)
    except ValueError as exc:
        raise RuntimeError("OAuth callback configuration is invalid.") from exc
    config_id = env.get("META_INSTAGRAM_CONFIG_ID", "").strip() if platform == "instagram" else None
    if platform == "instagram" and not config_id:
        raise RuntimeError("Meta Instagram unified-login configuration is not configured.")
    return OAuthProviderConfig(
        platform=platform,
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        graph_version=graph_version,
        config_id=config_id,
    )


def build_authorization_url(
    config: OAuthProviderConfig,
    *,
    state: str,
    environ: dict[str, str] | None = None,
) -> str:
    """Build a read-only consent URL with exact configured callback and state."""
    if not isinstance(state, str) or len(state) < 32:
        raise ValueError("OAuth state is invalid.")
    scopes = PROVIDER_SCOPES.get(config.platform)
    if not scopes:
        raise ValueError("Unsupported OAuth platform.")
    if config.platform == "youtube":
        params = {
            "client_id": config.client_id,
            "redirect_uri": config.redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "state": state,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        }
        return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"

    version = config.graph_version
    if not version:
        raise ValueError("Meta OAuth API version is not configured.")
    params = {
        "client_id": config.client_id,
        "redirect_uri": config.redirect_uri,
        "response_type": "code",
        "state": state,
    }
    if config.platform == "instagram":
        if not config.config_id:
            raise ValueError("Meta Instagram unified-login configuration is missing.")
        params.update({
            "config_id": config.config_id,
            "display": "popup",
            "override_default_response_type": "true",
            "prompt": "login",
        })
    else:
        params["scope"] = ",".join(scopes)
    return f"{META_DIALOG_URL.format(version=version)}?{urlencode(params)}"


async def exchange_authorization_code(
    config: OAuthProviderConfig,
    *,
    code: str,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Exchange a one-time authorization code server-side; never log tokens."""
    if not isinstance(code, str) or not code.strip():
        raise ValueError("An authorization code is required.")
    if config.platform == "youtube":
        endpoint = GOOGLE_TOKEN_URL
        data = {
            "code": code.strip(),
            "client_id": config.client_id,
            "client_secret": config.client_secret,
            "redirect_uri": config.redirect_uri,
            "grant_type": "authorization_code",
        }
    elif config.platform in {"facebook", "instagram"} and config.graph_version:
        endpoint = META_TOKEN_URL.format(version=config.graph_version)
        data = {
            "code": code.strip(),
            "client_id": config.client_id,
            "client_secret": config.client_secret,
            "redirect_uri": config.redirect_uri,
        }
    else:
        raise ValueError("Unsupported or incomplete OAuth provider configuration.")

    async def send(http: httpx.AsyncClient) -> dict[str, Any]:
        if config.platform == "youtube":
            response = await http.post(endpoint, data=data)
        else:
            response = await http.get(endpoint, params=data)
        if response.status_code >= 400:
            raise RuntimeError("The provider rejected the authorization code.")
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError("The provider returned an invalid token response.") from exc
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise RuntimeError("The provider token response is incomplete.")
        # Exchange Meta's short-lived user token for a long-lived token when supported.
        # If the extension endpoint is unavailable, retain the valid short-lived token
        # and its expiry rather than failing an otherwise successful authorization.
        if config.platform in {"facebook", "instagram"} and config.graph_version:
            try:
                extended = await http.get(
                    endpoint,
                    params={
                        "grant_type": "fb_exchange_token",
                        "client_id": config.client_id,
                        "client_secret": config.client_secret,
                        "fb_exchange_token": str(payload["access_token"]),
                    },
                )
                if extended.status_code < 400:
                    extended_payload = extended.json()
                    if isinstance(extended_payload, dict) and extended_payload.get("access_token"):
                        payload = extended_payload
            except (httpx.HTTPError, ValueError):
                pass
        # Whitelist only expected credential metadata; callers encrypt token values.
        return {
            "access_token": str(payload["access_token"]),
            "refresh_token": str(payload["refresh_token"]) if payload.get("refresh_token") else None,
            "expires_in": int(payload["expires_in"]) if payload.get("expires_in") is not None else None,
            "token_type": str(payload.get("token_type") or "bearer"),
            "scope": str(payload.get("scope") or ""),
        }

    if client is not None:
        return await send(client)
    async with httpx.AsyncClient(timeout=20.0) as http:
        return await send(http)
