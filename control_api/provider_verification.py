"""Read-only identity checks for Google YouTube and Meta assets.

These adapters never publish, modify, or revoke anything. Access tokens are
accepted only as in-memory arguments and are never included in returned data
or log messages.
"""
from __future__ import annotations

import re
from typing import Any, Callable

import httpx

YOUTUBE_CHANNELS_URL = "https://youtube.googleapis.com/youtube/v3/channels"
META_GRAPH_BASE = "https://graph.facebook.com"

META_REQUIRED_PERMISSIONS = {
    "facebook": frozenset({"pages_show_list", "pages_read_engagement"}),
    "instagram": frozenset({"pages_show_list", "pages_read_engagement", "instagram_basic"}),
}


def missing_meta_permissions(permissions: list[dict[str, str]], platform: str) -> list[str]:
    """Return required Meta read permissions that are not explicitly granted."""
    required = META_REQUIRED_PERMISSIONS.get(platform)
    if required is None:
        raise ValueError("Unsupported Meta platform.")
    granted = {
        item.get("permission")
        for item in permissions
        if isinstance(item, dict) and item.get("status") == "granted"
    }
    return sorted(required - granted)


def _provider_error(response: httpx.Response) -> tuple[str, str | None]:
    """Map provider failures to a small safe status/code pair."""
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    code = error.get("code") if isinstance(error, dict) else None
    if response.status_code == 401 or code == 190:
        return "reauthorization_required", "invalid_or_expired_token"
    if response.status_code == 403 or code in (10, 200):
        return "permission_missing", "provider_permission_denied"
    return "provider_error", "provider_request_failed"


async def verify_youtube_identity(
    access_token: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Verify the authenticated user's channel via channels.list(mine=true)."""
    if not isinstance(access_token, str) or not access_token.strip():
        raise ValueError("A non-empty access token is required.")

    async def request(http: httpx.AsyncClient) -> dict[str, Any]:
        response = await http.get(
            YOUTUBE_CHANNELS_URL,
            params={"part": "id,snippet", "mine": "true", "maxResults": 50},
            headers={"Authorization": f"Bearer {access_token.strip()}"},
        )
        if response.status_code >= 400:
            state, code = _provider_error(response)
            return {
                "platform": "youtube",
                "status": state,
                "error_code": code,
                "accounts": [],
            }

        payload = response.json()
        items = payload.get("items", []) if isinstance(payload, dict) else []
        accounts = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            snippet = item.get("snippet") or {}
            accounts.append({
                "external_account_id": str(item["id"]),
                "account_name": str(snippet.get("title") or "YouTube channel"),
            })
        return {
            "platform": "youtube",
            "status": "connected" if accounts else "no_channel",
            "error_code": None,
            "accounts": accounts,
        }

    if client is not None:
        return await request(client)
    async with httpx.AsyncClient(timeout=15.0) as http:
        return await request(http)


async def verify_meta_assets(
    access_token: str,
    graph_version: str,
    *,
    client: httpx.AsyncClient | None = None,
    token_encryptor: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Read Facebook Pages, linked Instagram accounts, and granted permissions.

    When supplied, token_encryptor encrypts each page token in-place before it
    leaves this adapter; plaintext page tokens are never returned.
    """
    if not isinstance(access_token, str) or not access_token.strip():
        raise ValueError("A non-empty access token is required.")
    if not re.fullmatch(r"v\d+\.\d+", graph_version or ""):
        raise ValueError("A valid Meta Graph API version is required.")

    async def request(http: httpx.AsyncClient) -> dict[str, Any]:
        base = f"{META_GRAPH_BASE}/{graph_version}"
        headers = {"Authorization": f"Bearer {access_token.strip()}"}
        pages_response, permissions_response = await __import__("asyncio").gather(
            http.get(
                f"{base}/me/accounts",
                params={
                    "fields": "id,name,tasks,access_token,instagram_business_account{id,username}",
                    "limit": 100,
                },
                headers=headers,
            ),
            http.get(f"{base}/me/permissions", headers=headers),
        )

        if pages_response.status_code >= 400:
            state, code = _provider_error(pages_response)
            return {
                "platform": "meta",
                "status": state,
                "error_code": code,
                "facebook_pages": [],
                "instagram_accounts": [],
                "permissions": [],
            }

        pages_payload = pages_response.json()
        raw_pages = pages_payload.get("data", []) if isinstance(pages_payload, dict) else []
        pages: list[dict[str, Any]] = []
        instagram_accounts: list[dict[str, Any]] = []
        for page in raw_pages if isinstance(raw_pages, list) else []:
            if not isinstance(page, dict) or not page.get("id"):
                continue
            page_id = str(page["id"])
            pages.append({
                "external_account_id": page_id,
                "account_name": str(page.get("name") or "Facebook Page"),
                "tasks": [
                    str(task) for task in (page.get("tasks") or [])
                    if isinstance(task, str)
                ],
                **({"_page_access_token_ciphertext": token_encryptor(str(page.get("access_token") or access_token.strip()))} if token_encryptor else {}),
            })
            instagram = page.get("instagram_business_account")
            if isinstance(instagram, dict) and instagram.get("id"):
                instagram_accounts.append({
                    "external_account_id": str(instagram["id"]),
                    "account_name": str(
                        instagram.get("username") or "Instagram Professional account"
                    ),
                    "facebook_page_id": page_id,
                })

        permissions: list[dict[str, str]] = []
        permissions_error: str | None = None
        if permissions_response.status_code >= 400:
            _, permissions_error = _provider_error(permissions_response)
        else:
            permissions_payload = permissions_response.json()
            raw_permissions = (
                permissions_payload.get("data", [])
                if isinstance(permissions_payload, dict) else []
            )
            for item in raw_permissions if isinstance(raw_permissions, list) else []:
                if isinstance(item, dict) and item.get("permission"):
                    permissions.append({
                        "permission": str(item["permission"]),
                        "status": str(item.get("status") or "unknown"),
                    })

        return {
            "platform": "meta",
            "status": "connected" if pages else "no_pages",
            "error_code": None,
            "facebook_pages": pages,
            "instagram_accounts": instagram_accounts,
            "permissions": permissions,
            "permissions_error_code": permissions_error,
        }

    if client is not None:
        return await request(client)
    async with httpx.AsyncClient(timeout=15.0) as http:
        return await request(http)
