from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from control_api.main import _studio_media_asset_is_referenced


class StudioMediaReferenceTests(unittest.TestCase):
    def _supabase(self, draft_rows=None, job_rows=None):
        draft = MagicMock()
        jobs = MagicMock()
        for query in (draft, jobs):
            query.select.return_value = query
            query.eq.return_value = query
            query.is_.return_value = query
            query.in_.return_value = query
            query.limit.return_value = query
        draft.execute.return_value = SimpleNamespace(data=draft_rows or [])
        jobs.execute.return_value = SimpleNamespace(data=job_rows or [])
        client = MagicMock()
        client.table.side_effect = lambda name: {"studio_drafts": draft, "studio_publish_jobs": jobs}[name]
        return client, draft, jobs

    def test_archived_draft_does_not_block_deletion(self):
        client, draft, jobs = self._supabase()
        self.assertIsNone(_studio_media_asset_is_referenced(client, "asset-1", with_reason=True))
        draft.is_.assert_called_once_with("archived_at", "null")
        jobs.in_.assert_called_once_with("status", [
            "queued", "preparing", "publishing", "skipped_waiting_approval",
            "failed_retryable", "uncertain",
        ])

    def test_terminal_job_does_not_block_deletion(self):
        client, _, _ = self._supabase()
        self.assertIsNone(_studio_media_asset_is_referenced(client, "asset-1", with_reason=True))

    def test_active_draft_blocks_with_specific_arabic_reason(self):
        client, _, _ = self._supabase(draft_rows=[{"id": "draft-1"}])
        self.assertEqual(
            _studio_media_asset_is_referenced(client, "asset-1", with_reason=True),
            "مرتبط بمسودة نشطة",
        )

    def test_active_job_blocks_with_specific_arabic_reason(self):
        client, _, _ = self._supabase(job_rows=[{"id": "job-1"}])
        self.assertEqual(
            _studio_media_asset_is_referenced(client, "asset-1", with_reason=True),
            "مرتبط بمهمة نشر/جدولة قيد التنفيذ أو الانتظار",
        )


if __name__ == "__main__":
    unittest.main()
