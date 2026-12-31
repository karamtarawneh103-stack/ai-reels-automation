"""Pre-launch backend hardening: Graph version source, token renewal, error codes."""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from control_api import main as api_main
from control_api.live_publish import LivePublishError, execute_live_publish_now
from control_api.main import app, get_authenticated_context
from control_api.meta_graph import configured_graph_version, is_valid_graph_version
from control_api.youtube_auth import (
    YouTubeTokenRefreshError,
    ensure_fresh_youtube_access_token,
)

OWNER_ID = "b969d0e5-035d-40db-a38f-3e3dda783936"


class _Vault:
    def decrypt(self, value: str) -> str:
        return f"plain-{value}"

    def encrypt(self, value: str) -> str:
        return f"enc-{value}"


class GraphVersionSourceTests(unittest.TestCase):
    def test_only_exact_major_minor_versions_are_accepted(self):
        for value in ("v27.0", "v9.12"):
            self.assertTrue(is_valid_graph_version(value))
        for value in ("", "27.0", "v27", "v27.0/", "v27.0 ", None, 27):
            self.assertFalse(is_valid_graph_version(value))

    def test_configured_version_is_read_from_the_environment_only(self):
        self.assertEqual(configured_graph_version({"META_GRAPH_VERSION": " v27.0 "}), "v27.0")
        self.assertIsNone(configured_graph_version({}))
        self.assertIsNone(configured_graph_version({"META_GRAPH_VERSION": "latest"}))

    def test_publish_now_fails_closed_without_a_configured_version(self):
        supabase = MagicMock()
        with patch.dict("os.environ", {"META_GRAPH_VERSION": ""}):
            with self.assertRaises(LivePublishError) as raised:
                asyncio.run(execute_live_publish_now(
                    supabase=supabase,
                    owner_user_id=OWNER_ID,
                    platforms=["facebook"],
                    title="",
                    caption="نص تجريبي",
                    facebook_post_type="text",
                    facebook_page_id="fb-page-1",
                    confirm_live=True,
                    allowed_owner_ids=[OWNER_ID],
                    vault=_Vault(),
                    http_client=MagicMock(),
                ))
        self.assertEqual(raised.exception.error_code, "meta_graph_version_missing")
        self.assertEqual(raised.exception.status_code, 503)
        # Nothing was reserved, read or uploaded: the attempt can be retried after the fix.
        supabase.table.assert_not_called()
        supabase.storage.from_.assert_not_called()

    def test_youtube_only_publish_does_not_need_a_graph_version(self):
        supabase = MagicMock()
        supabase.table.side_effect = RuntimeError("stop after the version gate")
        with patch.dict("os.environ", {"META_GRAPH_VERSION": ""}):
            with self.assertRaises(Exception) as raised:
                asyncio.run(execute_live_publish_now(
                    supabase=supabase,
                    owner_user_id=OWNER_ID,
                    platforms=["youtube"],
                    title="عنوان",
                    caption="وصف",
                    confirm_live=True,
                    allowed_owner_ids=[OWNER_ID],
                    vault=_Vault(),
                    http_client=MagicMock(),
                ))
        self.assertNotEqual(getattr(raised.exception, "error_code", ""), "meta_graph_version_missing")


class YouTubeTokenRenewalTests(unittest.TestCase):
    def _connection(self, **overrides):
        row = {
            "id": "conn-1",
            "access_token_ciphertext": "stored",
            "refresh_token_ciphertext": "refresh",
            "token_expires_at": "2099-01-01T00:00:00+00:00",
        }
        row.update(overrides)
        return row

    def test_valid_token_is_returned_without_any_refresh(self):
        supabase = MagicMock()
        with patch("control_api.youtube_auth.refresh_youtube_access_token", new_callable=AsyncMock) as refresh:
            token = asyncio.run(ensure_fresh_youtube_access_token(
                supabase=supabase, vault=_Vault(), connection=self._connection(), owner_user_id=OWNER_ID,
            ))
        self.assertEqual(token, "plain-stored")
        refresh.assert_not_awaited()
        supabase.table.assert_not_called()

    def test_expiring_token_is_renewed_and_persisted_for_the_owner(self):
        update = MagicMock()
        update.update.return_value = update
        update.eq.return_value = update
        supabase = MagicMock()
        supabase.table.return_value = update
        refreshed = {"access_token": "fresh", "token_expires_at": "2099-02-01T00:00:00+00:00"}
        with patch("control_api.youtube_auth.load_provider_config", return_value=SimpleNamespace(platform="youtube")), patch(
            "control_api.youtube_auth.refresh_youtube_access_token", new_callable=AsyncMock, return_value=refreshed
        ) as refresh:
            token = asyncio.run(ensure_fresh_youtube_access_token(
                supabase=supabase,
                vault=_Vault(),
                connection=self._connection(token_expires_at="2020-01-01T00:00:00+00:00"),
                owner_user_id=OWNER_ID,
            ))
        self.assertEqual(token, "fresh")
        self.assertEqual(refresh.await_args.kwargs["refresh_token"], "plain-refresh")
        supabase.table.assert_called_once_with("platform_connections")
        stored = update.update.call_args.args[0]
        self.assertEqual(stored["access_token_ciphertext"], "enc-fresh")
        self.assertEqual(stored["token_expires_at"], "2099-02-01T00:00:00+00:00")
        self.assertIsNone(stored["last_error_code"])
        self.assertEqual([call.args for call in update.eq.call_args_list], [("id", "conn-1"), ("owner_user_id", OWNER_ID)])

    def test_missing_refresh_token_keeps_the_stored_token_unless_required(self):
        connection = self._connection(token_expires_at=None, refresh_token_ciphertext=None)
        token = asyncio.run(ensure_fresh_youtube_access_token(
            supabase=MagicMock(), vault=_Vault(), connection=connection, owner_user_id=OWNER_ID,
        ))
        self.assertEqual(token, "plain-stored")
        with self.assertRaises(YouTubeTokenRefreshError) as raised:
            asyncio.run(ensure_fresh_youtube_access_token(
                supabase=MagicMock(), vault=_Vault(), connection=connection, owner_user_id=OWNER_ID,
                require_refresh_token=True,
            ))
        self.assertEqual(raised.exception.error_code, "missing_refresh_token")

    def test_missing_oauth_configuration_is_reported_as_a_refresh_error(self):
        with patch("control_api.youtube_auth.load_provider_config", side_effect=RuntimeError("not configured")):
            with self.assertRaises(YouTubeTokenRefreshError) as raised:
                asyncio.run(ensure_fresh_youtube_access_token(
                    supabase=MagicMock(),
                    vault=_Vault(),
                    connection=self._connection(token_expires_at="2020-01-01T00:00:00+00:00"),
                    owner_user_id=OWNER_ID,
                ))
        self.assertEqual(raised.exception.error_code, "provider_config_missing")


class _Query:
    """Chainable stand-in for a Supabase table query that returns fixed rows."""

    def __init__(self, rows):
        self._rows = rows

    def __getattr__(self, _name):
        return lambda *args, **kwargs: self

    def execute(self):
        return SimpleNamespace(data=self._rows)


class ContentLibraryTokenRenewalRouteTests(unittest.TestCase):
    def setUp(self):
        self.user = SimpleNamespace(id=OWNER_ID)
        self.supabase = MagicMock()
        app.dependency_overrides[get_authenticated_context] = lambda: (self.user, self.supabase)
        self.addCleanup(app.dependency_overrides.pop, get_authenticated_context, None)

    def test_library_requests_refresh_fields_and_reports_reconnect_when_renewal_fails(self):
        rows = [{
            "id": "conn-1", "platform": "youtube", "external_account_id": "UC123", "account_name": "قناة",
            "access_token_ciphertext": "stored", "refresh_token_ciphertext": "refresh",
            "token_expires_at": "2020-01-01T00:00:00+00:00", "connection_status": "connected",
        }]
        selected: list[str] = []

        class Recording(_Query):
            def select(self, columns):
                selected.append(columns)
                return self

        self.supabase.table.return_value = Recording(rows)
        failure = YouTubeTokenRefreshError("invalid_grant", "rejected")
        with patch.object(api_main, "TokenVault", return_value=_Vault()), patch.object(
            api_main, "ensure_fresh_youtube_access_token", new_callable=AsyncMock, side_effect=failure
        ) as ensure:
            response = TestClient(app).get("/api/v1/content", headers={"Authorization": "Bearer t"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("refresh_token_ciphertext", selected[0])
        self.assertIn("token_expires_at", selected[0])
        ensure.assert_awaited_once()
        body = response.json()
        self.assertEqual(body["items"], [])
        self.assertEqual(body["sources"][0]["status"], "reauthorization_required")
        self.assertNotIn("stored", response.text)
        self.assertNotIn("refresh", response.text.replace("reauthorization_required", ""))

    def test_platform_stats_report_missing_graph_version_instead_of_calling_meta(self):
        rows = [{
            "id": "conn-2", "platform": "facebook", "external_account_id": "fb-page-1",
            "account_name": "صفحة", "access_token_ciphertext": "stored",
        }]
        self.supabase.table.return_value = _Query(rows)
        with patch.dict("os.environ", {"META_GRAPH_VERSION": ""}), patch.object(
            api_main.httpx, "AsyncClient"
        ) as http_client:
            http = MagicMock()
            http.get = AsyncMock()
            http_client.return_value.__aenter__ = AsyncMock(return_value=http)
            http_client.return_value.__aexit__ = AsyncMock(return_value=False)
            response = TestClient(app).get("/api/v1/platform-stats", headers={"Authorization": "Bearer t"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["stats"]["facebook"],
            {"status": "unavailable", "reason": "meta_graph_version_not_configured"},
        )
        http.get.assert_not_awaited()


class PublishNowErrorCodeTests(unittest.TestCase):
    def setUp(self):
        user = SimpleNamespace(id=OWNER_ID)
        app.dependency_overrides[get_authenticated_context] = lambda: (user, MagicMock())
        self.addCleanup(app.dependency_overrides.pop, get_authenticated_context, None)

    def test_machine_readable_error_code_is_returned_in_a_header(self):
        failure = LivePublishError("duplicate_publish_in_flight", "قيد المعالجة", status_code=409)
        with patch.object(api_main, "execute_live_publish_now", new_callable=AsyncMock, side_effect=failure):
            response = TestClient(app).post(
                "/api/v1/studio/publish-now",
                json={"platforms": ["facebook"], "caption": "نص", "confirm_live": True},
                headers={"Authorization": "Bearer t"},
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.headers.get("X-HT-Error-Code"), "duplicate_publish_in_flight")
        self.assertEqual(response.json()["detail"], "قيد المعالجة")

    def test_client_idempotency_key_is_forwarded_to_the_publisher(self):
        with patch.object(api_main, "execute_live_publish_now", new_callable=AsyncMock, return_value={"status": "published"}) as execute:
            response = TestClient(app).post(
                "/api/v1/studio/publish-now",
                json={
                    "platforms": ["facebook"], "caption": "نص", "confirm_live": True,
                    "idempotency_key": "3f0c1d1e-5a1b-4c7e-9a43-0c5d2b9e7f10",
                },
                headers={"Authorization": "Bearer t"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(execute.await_args.kwargs["idempotency_key"], "3f0c1d1e-5a1b-4c7e-9a43-0c5d2b9e7f10")


class SharedSupabaseClientTests(unittest.TestCase):
    ENV = {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_KEY": "service-key-one", "SUPABASE_SERVICE_ROLE_KEY": ""}

    def setUp(self):
        self._reset()
        self.addCleanup(self._reset)

    @staticmethod
    def _reset():
        api_main._supabase_client = None
        api_main._supabase_client_config = None

    def test_one_client_is_built_and_reused_across_requests(self):
        built = []
        def factory(url, key):
            built.append((url, key))
            return object()
        with patch.dict("os.environ", self.ENV), patch.object(api_main, "create_client", side_effect=factory):
            first = api_main.get_supabase_client()
            second = api_main.get_supabase_client()
        self.assertIs(first, second)
        self.assertEqual(built, [("https://example.supabase.co", "service-key-one")])

    def test_concurrent_first_use_builds_exactly_one_client(self):
        import threading
        import time

        built = []
        def factory(url, key):
            time.sleep(0.05)
            built.append(1)
            return object()
        results = []
        with patch.dict("os.environ", self.ENV), patch.object(api_main, "create_client", side_effect=factory):
            threads = [threading.Thread(target=lambda: results.append(api_main.get_supabase_client())) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(len(built), 1)
        self.assertEqual(len({id(client) for client in results}), 1)

    def test_rotated_credentials_build_a_new_client(self):
        with patch.dict("os.environ", self.ENV), patch.object(api_main, "create_client", side_effect=lambda u, k: object()):
            first = api_main.get_supabase_client()
            with patch.dict("os.environ", {"SUPABASE_SERVICE_KEY": "service-key-two"}):
                second = api_main.get_supabase_client()
        self.assertIsNot(first, second)

    def test_failed_initialisation_is_not_cached_and_does_not_leak_the_key(self):
        from fastapi import HTTPException

        with patch.dict("os.environ", self.ENV):
            with patch.object(api_main, "create_client", side_effect=RuntimeError("service-key-one")):
                with self.assertRaises(HTTPException) as raised:
                    api_main.get_supabase_client()
            self.assertEqual(raised.exception.status_code, 503)
            self.assertNotIn("service-key-one", str(raised.exception.detail))
            self.assertIsNone(api_main._supabase_client)
            with patch.object(api_main, "create_client", return_value="client"):
                self.assertEqual(api_main.get_supabase_client(), "client")

    def test_missing_configuration_still_fails_closed(self):
        from fastapi import HTTPException

        with patch.dict("os.environ", {"SUPABASE_URL": "", "SUPABASE_SERVICE_KEY": "", "SUPABASE_SERVICE_ROLE_KEY": ""}):
            with self.assertRaises(HTTPException) as raised:
                api_main.get_supabase_client()
        self.assertEqual(raised.exception.status_code, 503)

    def test_only_a_digest_of_the_key_is_kept_for_comparison(self):
        with patch.dict("os.environ", self.ENV), patch.object(api_main, "create_client", return_value=object()):
            api_main.get_supabase_client()
        self.assertNotIn("service-key-one", repr(api_main._supabase_client_config))


class WorkflowStateParallelReadsTests(unittest.TestCase):
    def setUp(self):
        self.supabase = MagicMock()
        app.dependency_overrides[get_authenticated_context] = lambda: (SimpleNamespace(id=OWNER_ID), self.supabase)
        self.addCleanup(app.dependency_overrides.pop, get_authenticated_context, None)

    def _repository(self, delay=0.0, failing=None):
        import time

        calls = []

        def read(name, value):
            def run(*args):
                calls.append((name, args))
                time.sleep(delay)
                if name == failing:
                    raise RuntimeError("database unavailable")
                return value
            return run

        repository = MagicMock()
        repository.list_approvals.side_effect = read("approvals", [{"id": "a1"}])
        repository.list_events.side_effect = read("events", [{"id": "e1"}])
        repository.list_schedules.side_effect = read("schedules", [])
        repository.list_publish_jobs.side_effect = read("publish_jobs", [{"id": "j1"}])
        return repository, calls

    def test_reads_run_side_by_side_after_reconciliation_and_keep_their_arguments(self):
        import time

        repository, calls = self._repository(delay=0.25)
        with patch.object(api_main, "SupabaseStudioRepository", return_value=repository):
            started = time.perf_counter()
            response = TestClient(app).get("/api/v1/studio/workflow-state", headers={"Authorization": "Bearer t"})
            elapsed = time.perf_counter() - started
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["approvals"], [{"id": "a1"}])
        self.assertEqual(body["events"], [{"id": "e1"}])
        self.assertEqual(body["schedules"], [])
        self.assertEqual(body["publish_jobs"], [{"id": "j1"}])
        self.assertEqual(sorted(calls), sorted([
            ("approvals", (OWNER_ID,)), ("events", (OWNER_ID, 200)),
            ("schedules", (OWNER_ID,)), ("publish_jobs", (OWNER_ID, 200)),
        ]))
        self.assertLess(elapsed, 0.75, "four 0.25s reads must not run one after another")
        self.supabase.rpc.assert_called_once_with("reconcile_stale_studio_publish_jobs", {"p_owner_user_id": OWNER_ID})

    def test_a_failed_read_still_returns_the_safe_503(self):
        repository, _calls = self._repository(failing="events")
        with patch.object(api_main, "SupabaseStudioRepository", return_value=repository):
            response = TestClient(app).get("/api/v1/studio/workflow-state", headers={"Authorization": "Bearer t"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("database unavailable", response.text)


class BlockingReadsLeaveTheEventLoopTests(unittest.TestCase):
    def test_initial_dashboard_reads_are_plain_functions_run_in_the_threadpool(self):
        import inspect

        for name in (
            "list_connections", "list_studio_drafts", "list_studio_approvals", "get_studio_workflow_state",
            "list_studio_workflow_events", "list_studio_automation_schedules",
            "list_studio_publish_jobs", "list_studio_media",
        ):
            handler = getattr(api_main, name)
            self.assertFalse(inspect.iscoroutinefunction(handler), name)

    def test_duplicate_recent_media_endpoint_is_gone(self):
        # The Publish Now card reuses the editor's media library list.
        self.assertTrue(hasattr(api_main, "list_studio_media"))
        self.assertFalse(hasattr(api_main, "list_recent_studio_media_assets"))
        response = TestClient(app).get("/api/v1/studio/media-assets/recent", headers={"Authorization": "Bearer t"})
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
