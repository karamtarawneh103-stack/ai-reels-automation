import asyncio
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

from fastapi import HTTPException, Response

from control_api.main import (
    _cleanup_stale_studio_media_assets,
    _studio_media_asset_is_referenced,
    complete_studio_media_upload,
    create_studio_media_upload_url,
    delete_studio_media,
    get_studio_media_download_url,
)
from control_api.studio_media import (
    StudioMediaUploadRequest,
    classify_storage_remove_result,
    is_storage_remove_not_found_exception,
)


def make_query(execute_side_effect=None, execute_return=None):
    query = MagicMock()
    for method in ("select", "eq", "in_", "is_", "lt", "gte", "limit", "update", "order"):
        getattr(query, method).return_value = query
    if execute_side_effect is not None:
        query.execute.side_effect = execute_side_effect
    else:
        query.execute.return_value = execute_return or SimpleNamespace(data=[])
    return query


def make_remote_response(status_code=206, headers=None, body=b"X" * 32):
    remote = MagicMock()
    remote.status_code = status_code
    remote.headers = headers or {}
    async def chunks():
        yield body
    remote.aiter_bytes = chunks
    stream_context = MagicMock()
    stream_context.__aenter__ = AsyncMock(return_value=remote)
    stream_context.__aexit__ = AsyncMock(return_value=False)
    http_client = MagicMock()
    http_client.__aenter__ = AsyncMock(return_value=http_client)
    http_client.__aexit__ = AsyncMock(return_value=False)
    http_client.stream.return_value = stream_context
    return http_client


class StudioMediaSafetyTests(unittest.TestCase):
    def test_media_cleanup_skips_assets_referenced_by_a_publish_job(self):
        draft_query = make_query(execute_return=SimpleNamespace(data=[]))
        job_query = make_query(execute_return=SimpleNamespace(data=[{"id": "job-1"}]))
        client = MagicMock()
        client.table.side_effect = lambda name: {
            "studio_drafts": draft_query,
            "studio_publish_jobs": job_query,
        }[name]
        self.assertTrue(_studio_media_asset_is_referenced(client, "asset-1"))
        draft_query.eq.assert_any_call("media_asset_id", "asset-1")
        draft_query.eq.assert_any_call("status", "draft")
        draft_query.is_.assert_called_once_with("archived_at", "null")
        job_query.eq.assert_called_with("media_asset_id", "asset-1")
        job_query.in_.assert_called_once_with("status", [
            "queued", "preparing", "publishing", "skipped_waiting_approval",
            "failed_retryable", "uncertain",
        ])

    def test_media_cleanup_allows_unreferenced_asset(self):
        draft_query = make_query(execute_return=SimpleNamespace(data=[]))
        job_query = make_query(execute_return=SimpleNamespace(data=[]))
        client = MagicMock()
        client.table.side_effect = lambda name: {
            "studio_drafts": draft_query,
            "studio_publish_jobs": job_query,
        }[name]
        self.assertFalse(_studio_media_asset_is_referenced(client, "asset-2"))

    def test_media_cleanup_reference_check_fails_closed_on_query_error(self):
        draft_query = make_query(execute_side_effect=RuntimeError("schema unavailable"))
        client = MagicMock()
        client.table.return_value = draft_query
        with self.assertRaisesRegex(RuntimeError, "schema unavailable"):
            _studio_media_asset_is_referenced(client, "asset-3")

    def _asset(self, status="upload_pending", media_type="image", mime_type="image/jpeg"):
        return {
            "id": "asset-1",
            "storage_path": "owner-A/asset-1.jpg",
            "mime_type": mime_type,
            "media_type": media_type,
            "size_bytes": 64,
            "status": status,
        }

    def _run_complete(self, supabase, remote, asset_id="asset-1"):
        from control_api.main import httpx
        user = SimpleNamespace(id="owner-A")
        response = Response()
        with patch.object(httpx, "AsyncClient", return_value=remote):
            result = asyncio.run(complete_studio_media_upload(asset_id, response, (user, supabase)))
        return result, response

    def test_complete_rejects_206_without_content_range_and_200_ok(self):
        for status_code, headers in (
            (206, {"content-length": "32"}),
            (200, {"content-length": "64"}),
        ):
            with self.subTest(status_code=status_code):
                query = make_query(execute_side_effect=[
                    SimpleNamespace(data=[self._asset()]),
                    SimpleNamespace(data=[{"id": "asset-1"}]),
                ])
                supabase = MagicMock()
                supabase.table.return_value = query
                supabase.storage.from_.return_value.remove.return_value = [{"name": "owner-A/asset-1.jpg"}]
                remote = make_remote_response(status_code=status_code, headers=headers, body=bytes.fromhex("ffd8ff") + b"0" * 29)
                with self.assertRaises(HTTPException) as raised:
                    self._run_complete(supabase, remote)
                self.assertEqual(raised.exception.status_code, 422)
                self.assertEqual(query.update.call_args.args[0]["status"], "failed")
                supabase.storage.from_.return_value.remove.assert_called_once()

    def test_complete_rejects_magic_bytes_and_media_type_mismatch(self):
        cases = (
            (self._asset(), 206, {"content-range": "bytes 0-31/64"}, b"X" * 32),
            (self._asset(media_type="video"), None, None, None),
        )
        for asset, status_code, headers, body in cases:
            with self.subTest(media_type=asset["media_type"], status_code=status_code):
                query = make_query(execute_side_effect=[
                    SimpleNamespace(data=[asset]),
                    SimpleNamespace(data=[{"id": "asset-1"}]),
                ])
                supabase = MagicMock()
                supabase.table.return_value = query
                supabase.storage.from_.return_value.remove.return_value = [{"name": "owner-A/asset-1.jpg"}]
                remote = make_remote_response(status_code, headers, body) if status_code else MagicMock()
                with self.assertRaises(HTTPException) as raised:
                    self._run_complete(supabase, remote)
                self.assertEqual(raised.exception.status_code, 422)
                self.assertEqual(query.update.call_args.args[0]["status"], "failed")
                supabase.storage.from_.return_value.remove.assert_called_once()

    def test_complete_does_not_resurrect_failed_or_deleted_asset(self):
        for status in ("failed", "deleted"):
            with self.subTest(status=status):
                query = make_query(execute_return=SimpleNamespace(data=[self._asset(status=status)]))
                supabase = MagicMock()
                supabase.table.return_value = query
                with self.assertRaises(HTTPException) as raised:
                    asyncio.run(complete_studio_media_upload("asset-1", Response(), (SimpleNamespace(id="owner-A"), supabase)))
                self.assertEqual(raised.exception.status_code, 409)
                query.update.assert_not_called()
                supabase.storage.from_.return_value.remove.assert_not_called()

        # Simulate a concurrent request changing upload_pending to ready before
        # the conditional failed update: zero affected rows must preserve Storage.
        query = make_query(execute_side_effect=[
            SimpleNamespace(data=[self._asset(media_type="video")]),
            SimpleNamespace(data=[]),
        ])
        supabase = MagicMock()
        supabase.table.return_value = query
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(complete_studio_media_upload("asset-1", Response(), (SimpleNamespace(id="owner-A"), supabase)))
        self.assertEqual(raised.exception.status_code, 409)
        query.update.assert_called_once()
        supabase.storage.from_.return_value.remove.assert_not_called()

        # If cleanup claims the row after Range verification, the final ready
        # transition must also affect zero rows and leave Storage untouched.
        ready_race_query = make_query(execute_side_effect=[
            SimpleNamespace(data=[self._asset()]),
            SimpleNamespace(data=[]),
        ])
        ready_race_client = MagicMock()
        ready_race_client.table.return_value = ready_race_query
        ready_race_client.storage.from_.return_value.create_signed_url.return_value = {
            "signedURL": "https://example.test/verify"
        }
        from control_api.main import httpx
        ready_race_response = make_remote_response(
            206, {"content-range": "bytes 0-31/64"},
            bytes.fromhex("ffd8ff") + b"0" * 29,
        )
        with patch.object(httpx, "AsyncClient", return_value=ready_race_response):
            with self.assertRaises(HTTPException) as ready_error:
                asyncio.run(complete_studio_media_upload(
                    "asset-1", Response(), (SimpleNamespace(id="owner-A"), ready_race_client)
                ))
        self.assertEqual(ready_error.exception.status_code, 409)
        self.assertEqual(ready_race_query.update.call_args.args[0]["status"], "ready")
        ready_race_client.storage.from_.return_value.remove.assert_not_called()

    def test_media_complete_and_preview_block_cross_owner_idor(self):
        query = make_query(execute_side_effect=[
            SimpleNamespace(data=[]),
            SimpleNamespace(data=[]),
        ])
        supabase = MagicMock()
        supabase.table.return_value = query
        user = SimpleNamespace(id="owner-B")
        with self.assertRaises(HTTPException) as complete_error:
            asyncio.run(complete_studio_media_upload("asset-owned-by-A", Response(), (user, supabase)))
        with self.assertRaises(HTTPException) as preview_error:
            asyncio.run(get_studio_media_download_url("asset-owned-by-A", Response(), (user, supabase)))
        self.assertEqual(complete_error.exception.status_code, 404)
        self.assertEqual(preview_error.exception.status_code, 404)
        self.assertEqual(query.eq.call_args_list.count(call("owner_user_id", "owner-B")), 2)
        supabase.storage.from_.assert_not_called()

    def test_upload_url_caps_2h_pending_cleanup_and_fail_closed_503(self):
        payload = StudioMediaUploadRequest(
            filename="photo.jpg", media_type="image", mime_type="image/jpeg", size_bytes=64
        )
        user = SimpleNamespace(id="owner-A")

        for recent_count, pending_count, expected_status in ((20, 0, 429), (0, 5, 429)):
            with self.subTest(recent_count=recent_count, pending_count=pending_count):
                cleanup_pending = make_query(execute_return=SimpleNamespace(data=[]))
                cleanup_failed = make_query(execute_return=SimpleNamespace(data=[]))
                recent = make_query(execute_return=SimpleNamespace(data=[], count=recent_count))
                pending = make_query(execute_return=SimpleNamespace(data=[], count=pending_count))
                supabase = MagicMock()
                supabase.table.side_effect = [cleanup_pending, cleanup_failed, recent, pending]
                with self.assertRaises(HTTPException) as raised:
                    asyncio.run(create_studio_media_upload_url(payload, (user, supabase)))
                self.assertEqual(raised.exception.status_code, expected_status)

        cleanup_pending = make_query(execute_return=SimpleNamespace(data=[]))
        cleanup_failed = make_query(execute_return=SimpleNamespace(data=[]))
        recent = make_query(execute_side_effect=RuntimeError("database unavailable"))
        supabase = MagicMock()
        supabase.table.side_effect = [cleanup_pending, cleanup_failed, recent]
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(create_studio_media_upload_url(payload, (user, supabase)))
        self.assertEqual(raised.exception.status_code, 503)

    def test_payload_fingerprint_ignores_signed_url_and_tracks_asset_id(self):
        result = subprocess.run(
            ["node", "tests/studio_workflow_runtime_test.js"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_media_complete_and_preview_headers_and_ttl(self):
        query = make_query(execute_side_effect=[
            SimpleNamespace(data=[self._asset()]),
            SimpleNamespace(data=[{"id": "asset-1"}]),
        ])
        supabase = MagicMock()
        supabase.table.return_value = query
        bucket = supabase.storage.from_.return_value
        bucket.remove.return_value = [{"name": "owner-A/asset-1.jpg"}]
        bucket.create_signed_url.side_effect = [
            {"signedURL": "https://example.test/verify"},
            {"signedURL": "https://example.test/preview"},
        ]
        body = bytes.fromhex("ffd8ff") + b"0" * 29
        remote = make_remote_response(206, {"content-range": "bytes 0-31/64"}, body)
        result, response = self._run_complete(supabase, remote)
        self.assertEqual(result["status"], "ready")
        self.assertIn("private", response.headers["Cache-Control"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(bucket.create_signed_url.call_args_list, [
            call("owner-A/asset-1.jpg", 300),
            call("owner-A/asset-1.jpg", 600),
        ])

        preview_query = make_query(execute_return=SimpleNamespace(data=[{
            "storage_path": "owner-A/asset-1.jpg",
            "mime_type": "image/jpeg", "media_type": "image", "size_bytes": 64,
        }]))
        preview_client = MagicMock()
        preview_client.table.return_value = preview_query
        preview_bucket = preview_client.storage.from_.return_value
        preview_bucket.create_signed_url.return_value = {"signedURL": "https://example.test/download"}
        preview_response = Response()
        preview_result = asyncio.run(get_studio_media_download_url(
            "asset-1", preview_response, (SimpleNamespace(id="owner-A"), preview_client)
        ))
        self.assertEqual(preview_result["expires_in"], 600)
        self.assertIn("private", preview_response.headers["Cache-Control"])
        self.assertIn("no-store", preview_response.headers["Cache-Control"])
        preview_bucket.create_signed_url.assert_called_once_with("owner-A/asset-1.jpg", 600)

    def test_cleanup_recovers_after_db_failure_and_ignores_storage_403_500(self):
        from datetime import datetime, timedelta, timezone
        from storage3._sync.file_api import StorageApiError

        asset = {"id": "asset-1", "storage_path": "owner-A/asset-1.jpg", "status": "upload_pending"}
        now = datetime.now(timezone.utc)
        pending_scan_1 = make_query(execute_return=SimpleNamespace(data=[asset]))
        claim_1 = make_query(execute_return=SimpleNamespace(data=[{"id": "asset-1"}]))
        delete_1 = make_query(execute_side_effect=RuntimeError("DB unavailable"))
        failed_scan_1 = make_query(execute_return=SimpleNamespace(data=[]))
        pending_scan_2 = make_query(execute_return=SimpleNamespace(data=[]))
        failed_scan_2 = make_query(execute_return=SimpleNamespace(data=[asset]))
        delete_2 = make_query(execute_return=SimpleNamespace(data=[{"id": "asset-1"}]))
        supabase = MagicMock()
        empty_draft_ref_1 = make_query(execute_return=SimpleNamespace(data=[]))
        empty_job_ref_1 = make_query(execute_return=SimpleNamespace(data=[]))
        empty_draft_ref_2 = make_query(execute_return=SimpleNamespace(data=[]))
        empty_job_ref_2 = make_query(execute_return=SimpleNamespace(data=[]))
        supabase.table.side_effect = [
            pending_scan_1, claim_1, empty_draft_ref_1, empty_job_ref_1, delete_1, failed_scan_1,
            pending_scan_2, failed_scan_2, empty_draft_ref_2, empty_job_ref_2, delete_2,
        ]
        supabase.storage.from_.return_value.remove.side_effect = [
            [{"name": "owner-A/asset-1.jpg"}],
            [],
        ]
        _cleanup_stale_studio_media_assets(supabase, "owner-A", now)
        _cleanup_stale_studio_media_assets(supabase, "owner-A", now + timedelta(hours=25))
        self.assertEqual(claim_1.execute.call_count, 1)
        self.assertEqual(delete_1.execute.call_count, 1)
        self.assertEqual(delete_2.execute.call_count, 1)
        pending_scan_1.lt.assert_called_once_with("created_at", (now - timedelta(hours=2)).isoformat())
        failed_scan_1.lt.assert_called_once_with("updated_at", (now - timedelta(hours=24)).isoformat())
        failed_scan_2.lt.assert_called_once_with(
            "updated_at", (now + timedelta(hours=25) - timedelta(hours=24)).isoformat()
        )
        self.assertEqual(classify_storage_remove_result([]), "not_found_idempotent")
        self.assertEqual(
            classify_storage_remove_result([{"name": "owner-A/asset-1.jpg"}], "owner-A/asset-1.jpg"),
            "removed",
        )
        self.assertEqual(
            classify_storage_remove_result([{"name": "owner-A/other.jpg"}], "owner-A/asset-1.jpg"),
            "error",
        )
        self.assertEqual(
            classify_storage_remove_result([{"error": "Forbidden", "statusCode": "403"}]),
            "error",
        )
        self.assertTrue(is_storage_remove_not_found_exception(
            StorageApiError("Object not found", "not_found", "404")
        ))
        self.assertFalse(is_storage_remove_not_found_exception(
            StorageApiError("Forbidden", "Unauthorized", "403")
        ))

        # If another complete() wins the pending->ready transition, the atomic
        # cleanup claim affects zero rows and must never touch Storage.
        race_scan = make_query(execute_return=SimpleNamespace(data=[asset]))
        race_claim = make_query(execute_return=SimpleNamespace(data=[]))
        race_failed_scan = make_query(execute_return=SimpleNamespace(data=[]))
        race_client = MagicMock()
        race_client.table.side_effect = [race_scan, race_claim, race_failed_scan]
        _cleanup_stale_studio_media_assets(race_client, "owner-A", now)
        self.assertEqual(race_client.storage.from_.return_value.remove.call_count, 0)

        # Structured 403/500 responses must not mark either row deleted.
        pending_error_scan = make_query(execute_return=SimpleNamespace(data=[asset]))
        error_claim = make_query(execute_return=SimpleNamespace(data=[{"id": "asset-1"}]))
        failed_error_scan = make_query(execute_return=SimpleNamespace(data=[{
            "id": "asset-2", "storage_path": "owner-A/asset-2.jpg", "status": "failed",
        }]))
        errors_client = MagicMock()
        empty_draft_ref_3 = make_query(execute_return=SimpleNamespace(data=[]))
        empty_job_ref_3 = make_query(execute_return=SimpleNamespace(data=[]))
        empty_draft_ref_4 = make_query(execute_return=SimpleNamespace(data=[]))
        empty_job_ref_4 = make_query(execute_return=SimpleNamespace(data=[]))
        errors_client.table.side_effect = [
            pending_error_scan, error_claim, empty_draft_ref_3, empty_job_ref_3,
            failed_error_scan, empty_draft_ref_4, empty_job_ref_4,
        ]
        errors_client.storage.from_.return_value.remove.side_effect = [
            [{"error": "Forbidden", "statusCode": 403}],
            [{"error": "Internal Server Error", "statusCode": 500}],
        ]
        _cleanup_stale_studio_media_assets(errors_client, "owner-A", now)
        self.assertEqual(errors_client.storage.from_.return_value.remove.call_count, 2)
        self.assertEqual(error_claim.update.call_args.args[0]["status"], "failed")
        self.assertEqual(errors_client.table.call_count, 7)


class StudioMediaDeleteTests(unittest.TestCase):
    def _asset(self):
        return {"id": "asset-1", "owner_user_id": "owner-A",
                "storage_path": "owner-A/asset-1.jpg", "status": "ready"}

    def _run(self, client):
        return asyncio.run(delete_studio_media("asset-1", (SimpleNamespace(id="owner-A"), client)))

    def test_delete_ready_unreferenced_asset_and_mark_deleted(self):
        lookup = make_query(execute_return=SimpleNamespace(data=[self._asset()]))
        draft_ref = make_query(execute_return=SimpleNamespace(data=[]))
        job_ref = make_query(execute_return=SimpleNamespace(data=[]))
        claim = make_query(execute_return=SimpleNamespace(data=[{"id": "asset-1"}]))
        draft_ref_after = make_query(execute_return=SimpleNamespace(data=[]))
        job_ref_after = make_query(execute_return=SimpleNamespace(data=[]))
        retire = make_query(execute_return=SimpleNamespace(data=[{"id": "asset-1"}]))
        client = MagicMock()
        client.table.side_effect = [lookup, draft_ref, job_ref, claim, draft_ref_after, job_ref_after, retire]
        bucket = client.storage.from_.return_value
        bucket.remove.return_value = [{"name": "owner-A/asset-1.jpg"}]
        result = self._run(client)
        self.assertEqual(result["status"], "deleted")
        self.assertFalse(result["storage_already_missing"])
        bucket.remove.assert_called_once_with(["owner-A/asset-1.jpg"])
        self.assertEqual(retire.update.call_args.args[0]["status"], "deleted")

    def test_delete_rejects_asset_owned_by_another_user(self):
        lookup = make_query(execute_return=SimpleNamespace(data=[]))
        client = MagicMock()
        client.table.return_value = lookup
        with self.assertRaises(HTTPException) as raised:
            self._run(client)
        self.assertEqual(raised.exception.status_code, 404)
        client.storage.from_.assert_not_called()

    def test_delete_rejects_asset_referenced_by_draft_or_publish_job(self):
        for table_name in ("studio_drafts", "studio_publish_jobs"):
            with self.subTest(table_name=table_name):
                lookup = make_query(execute_return=SimpleNamespace(data=[self._asset()]))
                draft_ref = make_query(execute_return=SimpleNamespace(
                    data=[{"id": "draft-1"}] if table_name == "studio_drafts" else []))
                job_ref = make_query(execute_return=SimpleNamespace(
                    data=[{"id": "job-1"}] if table_name == "studio_publish_jobs" else []))
                client = MagicMock()
                client.table.side_effect = [lookup, draft_ref, job_ref]
                with self.assertRaises(HTTPException) as raised:
                    self._run(client)
                self.assertEqual(raised.exception.status_code, 409)
                client.storage.from_.assert_not_called()

    def test_delete_marks_row_when_storage_object_was_already_missing(self):
        lookup = make_query(execute_return=SimpleNamespace(data=[self._asset()]))
        draft_ref = make_query(execute_return=SimpleNamespace(data=[]))
        job_ref = make_query(execute_return=SimpleNamespace(data=[]))
        claim = make_query(execute_return=SimpleNamespace(data=[{"id": "asset-1"}]))
        draft_ref_after = make_query(execute_return=SimpleNamespace(data=[]))
        job_ref_after = make_query(execute_return=SimpleNamespace(data=[]))
        retire = make_query(execute_return=SimpleNamespace(data=[{"id": "asset-1"}]))
        client = MagicMock()
        client.table.side_effect = [lookup, draft_ref, job_ref, claim, draft_ref_after, job_ref_after, retire]
        client.storage.from_.return_value.remove.return_value = []
        result = self._run(client)
        self.assertTrue(result["storage_already_missing"])
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(retire.update.call_args.args[0]["status"], "deleted")



if __name__ == "__main__":
    unittest.main()



