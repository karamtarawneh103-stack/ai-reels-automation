from __future__ import annotations

from typing import Any, Protocol

from .studio_models import StudioPostPayload


class StudioRepository(Protocol):
    """Future persistence contract; deliberately no in-memory implementation is provided."""

    async def list_drafts(self, owner_user_id: str) -> list[dict[str, Any]]:
        """List an owner's drafts from a durable repository."""
        ...

    async def save_draft(
        self,
        owner_user_id: str,
        draft: StudioPostPayload,
    ) -> dict[str, Any]:
        """Persist a draft only when a durable repository is approved and configured."""
        ...

    async def delete_draft(self, owner_user_id: str, draft_id: str) -> bool:
        """Delete one owner-scoped draft from a durable repository."""
        ...

    async def record_event(
        self,
        owner_user_id: str,
        event: dict[str, Any],
    ) -> None:
        """Record an owner-scoped audit event in a durable repository."""
        ...
