"""HT STUDIO CONTROL API bootstrap.

This module intentionally exposes only a liveness endpoint. OAuth, account
data, publishing, and Supabase access are not enabled by this scaffold.
"""
from fastapi import FastAPI

app = FastAPI(
    title="HT STUDIO CONTROL API",
    version="0.1.0",
    description=(
        "Foundation for unified YouTube, Facebook Pages, and Instagram "
        "account management. No platform actions are enabled yet."
    ),
    docs_url="/api/docs",
    redoc_url=None,
)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    """Return process liveness without exposing configuration or secrets."""
    return {
        "status": "ok",
        "service": "ht-studio-control-api",
        "mode": "scaffold",
    }
