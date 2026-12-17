"""HT STUDIO CONTROL API.

Read-only account status API. Platform credentials remain server-side.
"""
from __future__ import annotations

import logging
import os
from typing import Any
from pathlib import Path

from fastapi.responses import FileResponse
from fastapi import Depends, FastAPI, HTTPException, Request, status
from supabase import Client, create_client

logger = logging.getLogger(__name__)

app = FastAPI(
    title="HT STUDIO CONTROL API",
    version="0.2.2",
    description=(
        "Authenticated, owner-scoped account status for YouTube, "
        "Facebook Pages, and Instagram. No publishing actions are exposed."
    ),
    docs_url="/api/docs",
    redoc_url=None,
)


def get_supabase_client() -> Client:
    """Create a server-side Supabase client; never return its credentials."""
    url = os.getenv("SUPABASE_URL", "").strip()
    service_key = (
        os.getenv("SUPABASE_SERVICE_KEY", "").strip()
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    )
    if not url or not service_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account service is not configured.",
        )
    try:
        return create_client(url, service_key)
    except Exception as exc:
        logger.error("Supabase client initialization failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account service is unavailable.",
        ) from exc


def get_authenticated_context(request: Request) -> tuple[Any, Client]:
    """Authenticate first, then return the user and server-side DB client."""
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    supabase = get_supabase_client()
    try:
        result = supabase.auth.get_user(token.strip())
        user = getattr(result, "user", None)
        if user is None or not getattr(user, "id", None):
            raise ValueError("Supabase Auth returned no user")
        return user, supabase
    except HTTPException:
        raise
    except Exception as exc:
        logger.info("Supabase access-token validation failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    """Serve the browser-based HT STUDIO control dashboard."""
    return FileResponse(Path(__file__).with_name("dashboard.html"), media_type="text/html")


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    """Return process liveness without exposing configuration or secrets."""
    return {
        "status": "ok",
        "service": "ht-studio-control-api",
        "mode": "read-only",
    }


@app.get("/api/v1/connections", tags=["connections"])
async def list_connections(
    context: tuple[Any, Client] = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """List only the authenticated user's platform connections.

    Token ciphertext and arbitrary metadata are intentionally excluded.
    """
    user, supabase = context
    try:
        result = (
            supabase.table("platform_connections")
            .select(
                "id,platform,external_account_id,account_name,connection_status,"
                "token_expires_at,granted_scopes,last_verified_at,last_error_code,"
                "created_at,updated_at"
            )
            .eq("owner_user_id", user.id)
            .order("created_at", desc=True)
            .execute()
        )
        rows = getattr(result, "data", None) or []
        return {"connections": rows, "count": len(rows)}
    except Exception as exc:
        logger.error(
            "Owner-scoped connection lookup failed for user %s: %s",
            user.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to load account connections.",
        ) from exc
