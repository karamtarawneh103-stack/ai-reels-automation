"""Growth analytics: which content brought new followers, read live and never stored."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from control_api import growth_analytics as ga
from control_api import main as api
from control_api.youtube_auth import YouTubeTokenRefreshError

OWNER = "00000000-0000-4000-8000-000000000001"
TODAY = date(2026, 12, 24)
ROUTE = "/api/v1/analytics/growth"
VIDEO_HEADERS = ["video", "views", "estimatedMinutesWatched", "subscribersGained", "likes", "comments", "shares"]


def report(names, *rows):
    return {"columnHeaders": [{"name": name} for name in names], "rows": [list(row) for row in rows]}


def video_row(video, views, gained, watched=None):
    row = {"video": video, "views": views, "estimatedMinutesWatched": views * 0.5, "subscribersGained": gained,
           "likes": 3, "comments": 2, "shares": 1}
    if watched is not None:
        row["averageViewPercentage"] = watched
    return row


class PeriodAndShapeTests(unittest.TestCase):
    def test_only_the_offered_periods_are_accepted(self):
        self.assertEqual(ga.report_period(28, TODAY), (date(2026, 11, 26), TODAY))
        self.assertEqual(ga.report_period(7, TODAY)[0], date(2026, 12, 17))
        for days in (0, 1, 30, 365, -7):
            with self.assertRaises(ValueError):
                ga.report_period(days, TODAY)

    def test_a_rate_needs_enough_views_and_a_ranking_needs_enough_videos(self):
        rows = [
            video_row("big", 4000, 8, 41.26),      # 2.0 per 1,000
            video_row("best", 500, 6, 62.0),       # 12.0 per 1,000
            video_row("mid", 1000, 5),             # 5.0 per 1,000
            video_row("tiny", 99, 9),              # too few views for a rate
            {"video": "", "views": 10},
        ]
        result = ga.build_youtube_growth(
            rows,
            [{"views": 6000, "estimatedMinutesWatched": 3000.44, "subscribersGained": 40, "subscribersLost": 7}],
            [{"subscribedStatus": "SUBSCRIBED", "views": 1500}, {"subscribedStatus": "unsubscribed", "views": 4500}],
            {"best": {"title": "Best clip", "published_at": "2026-12-01T10:00:00Z"}},
            date(2026, 11, 26), TODAY,
        )
        by_id = {item["video_id"]: item for item in result["videos"]}
        self.assertEqual(list(by_id), ["big", "best", "mid", "tiny"])
        self.assertEqual(by_id["best"]["subscribers_per_1000_views"], 12.0)
        self.assertEqual(by_id["big"]["average_view_percent"], 41.3)
        self.assertIsNone(by_id["mid"]["average_view_percent"])
        self.assertEqual((by_id["tiny"]["enough_data"], by_id["tiny"]["subscribers_per_1000_views"]), (False, None))
        self.assertEqual(by_id["tiny"]["subscribers_gained"], 9)
        self.assertEqual((by_id["best"]["title"], by_id["big"]["title"]), ("Best clip", ""))
        self.assertEqual(by_id["best"]["url"], "https://youtu.be/best")
        self.assertTrue(result["ranking_ready"])
        self.assertEqual(result["top_for_growth"], ["best", "mid", "big"])
        self.assertEqual(result["summary"], {
            "views": 6000, "watch_minutes": 3000.4, "subscribers_gained": 40, "subscribers_lost": 7,
            "net_subscribers": 33, "non_subscriber_view_share": 75.0, "videos": 4, "videos_with_enough_data": 3,
        })
        self.assertEqual(result["period"], {"start": "2026-11-26", "end": "2026-12-24", "days": 28})
        self.assertEqual((result["minimum_views_for_rate"], result["minimum_videos_for_ranking"]), (100, 3))

    def test_too_little_data_gives_numbers_without_a_ranking(self):
        result = ga.build_youtube_growth(
            [video_row("a", 500, 4), video_row("b", 300, 1), video_row("c", 20, 2)], [], None, {}, date(2026, 12, 17), TODAY
        )
        self.assertFalse(result["ranking_ready"])
        self.assertEqual(result["top_for_growth"], [])
        self.assertEqual(result["summary"]["videos_with_enough_data"], 2)
        self.assertEqual((result["summary"]["views"], result["summary"]["net_subscribers"]), (0, 0))
        self.assertIsNone(result["summary"]["non_subscriber_view_share"])

    def test_meta_platforms_report_what_stands_between_them_and_their_numbers(self):
        self.assertEqual(ga.meta_platform_status("facebook", None), {"status": "not_connected"})
        self.assertEqual(
            ga.meta_platform_status("facebook", {"granted_scopes": ["pages_show_list", "pages_read_engagement"]}),
            {"status": "needs_permission", "missing": ["read_insights"], "grant_via": "meta_app"},
        )
        self.assertEqual(
            ga.meta_platform_status("instagram", {"granted_scopes": None}),
            {"status": "needs_permission", "missing": ["instagram_manage_insights"], "grant_via": "login_configuration"},
        )
        self.assertEqual(
            ga.meta_platform_status("instagram", {"granted_scopes": ["instagram_basic", "instagram_manage_insights"]}),
            {"status": "not_built"},
        )


class PermissionSourceTests(unittest.TestCase):
    """The advice shown for a missing permission must match how each sign-in link is built."""

    def _query(self, platform):
        from urllib.parse import parse_qs, urlparse
        from control_api.oauth_providers import PROVIDER_SCOPES, OAuthProviderConfig, build_authorization_url
        config = OAuthProviderConfig(platform=platform, client_id="id", client_secret="s",
                                     redirect_uri="https://example.test/cb", graph_version="v27.0", config_id="cfg-1")
        return parse_qs(urlparse(build_authorization_url(config, state="s" * 40)).query), PROVIDER_SCOPES

    def test_a_reconnect_asks_for_the_reporting_permission_where_the_service_names_its_scopes(self):
        query, _scopes = self._query("facebook")
        self.assertNotIn(ga.META_INSIGHTS_SCOPES["facebook"], query["scope"][0].split(","))
        self.assertEqual(ga.PERMISSION_SOURCE["facebook"], "meta_app")
        query, _scopes = self._query("youtube")
        self.assertIn(ga.YOUTUBE_ANALYTICS_SCOPE, query["scope"][0].split(" "))
        self.assertEqual(ga.PERMISSION_SOURCE["youtube"], "reconnect")

    def test_instagram_permissions_come_from_the_login_configuration_not_from_this_service(self):
        query, _scopes = self._query("instagram")
        self.assertNotIn("scope", query)
        self.assertEqual(query["config_id"], ["cfg-1"])
        self.assertEqual(ga.PERMISSION_SOURCE["instagram"], "login_configuration")


class YouTubeReportTests(unittest.TestCase):
    def _fetch(self, handler, days=28):
        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                return await ga.fetch_youtube_growth("token-1", days=days, http=http, today=TODAY)
        return asyncio.run(run())

    def test_the_reports_are_requested_for_the_owners_channel_and_shaped(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            seen.append((request.url.host, request.url.path, params, request.headers.get("authorization")))
            if request.url.host == "youtube.googleapis.com":
                return httpx.Response(200, json={"items": [
                    {"id": "v1", "snippet": {"title": "عنوان أول", "publishedAt": "2026-12-10T08:00:00Z"}},
                    {"id": "v2", "snippet": {"title": "Second"}},
                ]})
            if params.get("dimensions") == "video":
                return httpx.Response(200, json=report(
                    [*VIDEO_HEADERS, "averageViewPercentage"], ["v1", 2000, 900.0, 10, 50, 5, 4, 38.44], ["v2", 150, 60.0, 3, 9, 1, 0, 71.0]
                ))
            if params.get("dimensions") == "subscribedStatus":
                return httpx.Response(200, json=report(["subscribedStatus", "views"], ["SUBSCRIBED", 430], ["UNSUBSCRIBED", 1720]))
            return httpx.Response(200, json=report(
                ["views", "estimatedMinutesWatched", "subscribersGained", "subscribersLost"], [2150, 960.0, 21, 4]
            ))

        result = self._fetch(handler)
        self.assertTrue(all(auth == "Bearer token-1" for *_rest, auth in seen))
        analytics = [params for host, path, params, _auth in seen if host == "youtubeanalytics.googleapis.com"]
        self.assertEqual(len(analytics), 3)
        for params in analytics:
            self.assertEqual((params["ids"], params["startDate"], params["endDate"]), ("channel==MINE", "2026-11-26", "2026-12-24"))
        per_video = next(params for params in analytics if params.get("dimensions") == "video")
        self.assertEqual((per_video["sort"], per_video["maxResults"]), ("-views", "50"))
        self.assertIn("subscribersGained", per_video["metrics"].split(","))
        details = next(params for host, _path, params, _auth in seen if host == "youtube.googleapis.com")
        self.assertEqual((details["part"], details["id"]), ("snippet", "v1,v2"))

        self.assertEqual([item["title"] for item in result["videos"]], ["عنوان أول", "Second"])
        self.assertEqual(result["videos"][0]["subscribers_per_1000_views"], 5.0)
        self.assertEqual(result["videos"][0]["average_view_percent"], 38.4)
        self.assertEqual(result["summary"]["net_subscribers"], 17)
        self.assertEqual(result["summary"]["non_subscriber_view_share"], 80.0)
        self.assertFalse(result["ranking_ready"])

    def test_optional_parts_may_fail_without_losing_the_report(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            if request.url.host == "youtube.googleapis.com":
                return httpx.Response(403, json={"error": {"message": "forbidden"}})
            if params.get("dimensions") == "video":
                calls.append(params["metrics"])
                if "averageViewPercentage" in params["metrics"]:
                    return httpx.Response(400, json={"error": {"message": "unsupported"}})
                return httpx.Response(200, json=report(VIDEO_HEADERS, ["v1", 300, 100.0, 2, 1, 0, 0]))
            if params.get("dimensions") == "subscribedStatus":
                return httpx.Response(500)
            return httpx.Response(200, json=report(["views", "subscribersGained", "subscribersLost"], [300, 2, 0]))

        result = self._fetch(handler, days=7)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("averageViewPercentage", calls[1])
        video = result["videos"][0]
        self.assertEqual((video["title"], video["average_view_percent"], video["subscribers_gained"]), ("", None, 2))
        self.assertIsNone(result["summary"]["non_subscriber_view_share"])
        self.assertEqual(result["period"]["days"], 7)

    def test_a_403_is_told_apart_by_googles_reason_not_by_its_number(self):
        disabled = {"error": {"code": 403, "status": "PERMISSION_DENIED",
                              "message": "YouTube Analytics API has not been used in project 123456 before or it is disabled.",
                              "errors": [{"reason": "accessNotConfigured", "domain": "usageLimits", "message": "x"}],
                              "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "SERVICE_DISABLED",
                                           "metadata": {"consumer": "projects/123456"}}]}}
        scope = {"error": {"code": 403, "status": "PERMISSION_DENIED", "errors": [{"reason": "insufficientPermissions"}]}}
        plain = {"error": {"code": 403, "message": "Forbidden", "errors": [{"reason": "forbidden", "domain": "global"}]}}
        odd = {"error": {"code": 403, "errors": [{"reason": "<script>alert(1)</script>"}, "x", {"reason": 7}], "details": "x"}}
        cases = [
            (disabled, "youtube_analytics_api_disabled", ("accessNotConfigured", "SERVICE_DISABLED", "PERMISSION_DENIED")),
            (scope, "youtube_analytics_forbidden", ("insufficientPermissions", "PERMISSION_DENIED")),
            (plain, "youtube_analytics_denied", ("forbidden",)),
            (odd, "youtube_analytics_denied", ()),
            ("not json", "youtube_analytics_denied", ()),
            ([1, 2], "youtube_analytics_denied", ()),
        ]
        for body, code, reasons in cases:
            def handler(_request, body=body):
                return httpx.Response(403, json=body) if not isinstance(body, str) else httpx.Response(403, text=body)
            with self.assertRaises(ga.AnalyticsError) as raised:
                self._fetch(handler)
            self.assertEqual((raised.exception.code, raised.exception.reasons), (code, reasons), body)
            self.assertNotIn("123456", str(raised.exception) + "".join(raised.exception.reasons))

    def test_a_refused_report_is_named_and_carries_nothing_from_the_platform(self):
        for status, code in ((401, "youtube_token_rejected"), (403, "youtube_analytics_denied"), (500, "youtube_analytics_failed")):
            def handler(_request, status=status):
                return httpx.Response(status, json={"error": {"message": "secret detail"}})
            with self.assertRaises(ga.AnalyticsError) as raised:
                self._fetch(handler)
            self.assertEqual((raised.exception.code, str(raised.exception)), (code, code))

        def totals_rejected(request: httpx.Request) -> httpx.Response:
            if dict(request.url.params).get("dimensions"):
                return httpx.Response(200, json=report(VIDEO_HEADERS))
            return httpx.Response(400)
        with self.assertRaises(ga.AnalyticsError) as raised:
            self._fetch(totals_rejected)
        self.assertEqual(raised.exception.code, "youtube_report_rejected")

    def test_an_empty_channel_is_a_report_with_no_videos(self):
        result = self._fetch(lambda _request: httpx.Response(200, json={"columnHeaders": [], "rows": []}))
        self.assertEqual((result["videos"], result["ranking_ready"], result["summary"]["videos"]), ([], False, 0))


def connection(platform, scopes, **extra):
    return {"id": f"{platform}-1", "platform": platform, "account_name": f"{platform} account", "granted_scopes": scopes,
            "access_token_ciphertext": "CIPHER-A", "refresh_token_ciphertext": "CIPHER-R", **extra}


YOUTUBE = connection("youtube", ["https://www.googleapis.com/auth/youtube.readonly", ga.YOUTUBE_ANALYTICS_SCOPE])
SAMPLE = {"period": {"start": "2026-11-26", "end": "2026-12-24", "days": 28}, "summary": {"views": 10}, "videos": []}


class GrowthRouteTests(unittest.TestCase):
    def setUp(self):
        self.rows: list[dict] = []
        self.db = MagicMock()
        query = self.db.table.return_value.select.return_value.eq.return_value.eq.return_value.order.return_value
        query.execute.side_effect = lambda: SimpleNamespace(data=self.rows)
        api.app.dependency_overrides[api.get_authenticated_context] = lambda: (SimpleNamespace(id=OWNER), self.db)
        self.addCleanup(api.app.dependency_overrides.clear)
        token = patch.object(api, "ensure_fresh_youtube_access_token", new_callable=AsyncMock, return_value="fresh-token")
        self.token = token.start()
        self.addCleanup(token.stop)
        fetch = patch.object(ga, "fetch_youtube_growth", new_callable=AsyncMock, return_value=dict(SAMPLE))
        self.fetch = fetch.start()
        self.addCleanup(fetch.stop)
        vault = patch.object(api, "TokenVault")
        vault.start()
        self.addCleanup(vault.stop)
        self.client = TestClient(api.app)

    def platforms(self, days=None):
        response = self.client.get(ROUTE, params={} if days is None else {"days": days})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_it_needs_a_session_and_an_offered_period(self):
        for days in (1, 30, 91):
            self.assertEqual(self.client.get(ROUTE, params={"days": days}).status_code, 422)
        self.assertEqual(self.client.get(ROUTE, params={"days": "x"}).status_code, 422)
        self.db.table.assert_not_called()
        api.app.dependency_overrides.clear()
        self.assertEqual(TestClient(api.app).get(ROUTE).status_code, 401)

    def test_nothing_connected_means_nothing_is_asked_of_any_platform(self):
        body = self.platforms()
        self.assertEqual(body, {"days": 28, "platforms": {
            "youtube": {"status": "not_connected"}, "facebook": {"status": "not_connected"}, "instagram": {"status": "not_connected"},
        }})
        self.token.assert_not_awaited()
        self.fetch.assert_not_awaited()

    def test_the_owners_connected_accounts_are_read_and_the_newest_of_each_is_used(self):
        self.rows = [
            YOUTUBE,
            connection("youtube", [], id="youtube-old"),
            connection("facebook", ["pages_show_list", "pages_read_engagement"]),
            connection("instagram", ["instagram_basic", "instagram_manage_insights"]),
        ]
        body = self.platforms(days=90)
        select = self.db.table.return_value.select.return_value
        self.db.table.assert_called_once_with("platform_connections")
        select.eq.assert_called_once_with("owner_user_id", OWNER)
        select.eq.return_value.eq.assert_called_once_with("connection_status", "connected")
        select.eq.return_value.eq.return_value.order.assert_called_once_with("created_at", desc=True)
        self.assertEqual(self.token.await_args.kwargs["connection"]["id"], "youtube-1")
        self.assertEqual(self.token.await_args.kwargs["owner_user_id"], OWNER)
        self.assertEqual((self.fetch.await_args.args, self.fetch.await_args.kwargs["days"]), (("fresh-token",), 90))
        self.assertEqual(body["days"], 90)
        self.assertEqual(body["platforms"]["youtube"], {"status": "ok", "account_name": "youtube account", **SAMPLE})
        self.assertEqual(body["platforms"]["facebook"],
                         {"status": "needs_permission", "missing": ["read_insights"], "grant_via": "meta_app"})
        self.assertEqual(body["platforms"]["instagram"], {"status": "not_built"})
        text = json.dumps(body)
        for secret in ("CIPHER", "fresh-token", "ciphertext", "granted_scopes"):
            self.assertNotIn(secret, text)

    def test_a_channel_without_the_reporting_permission_is_not_called(self):
        self.rows = [connection("youtube", ["https://www.googleapis.com/auth/youtube.upload"])]
        self.assertEqual(self.platforms()["platforms"]["youtube"],
                         {"status": "needs_permission", "missing": [ga.YOUTUBE_ANALYTICS_SCOPE], "grant_via": "reconnect"})
        self.token.assert_not_awaited()
        self.fetch.assert_not_awaited()

    def test_each_youtube_failure_has_its_own_plain_status(self):
        self.rows = [YOUTUBE]
        self.token.side_effect = YouTubeTokenRefreshError("refresh_token_missing", "no refresh token")
        with self.assertLogs("control_api.main", level="WARNING"):
            self.assertEqual(self.platforms()["platforms"]["youtube"], {"status": "reconnect_required"})
        self.fetch.assert_not_awaited()
        self.token.side_effect = None
        cases = [
            (ga.AnalyticsError("youtube_token_rejected"), {"status": "reconnect_required"}),
            (ga.AnalyticsError("youtube_analytics_forbidden"),
             {"status": "needs_permission", "missing": [ga.YOUTUBE_ANALYTICS_SCOPE], "grant_via": "reconnect"}),
            (ga.AnalyticsError("youtube_analytics_api_disabled", ["accessNotConfigured"]),
             {"status": "setup_required", "setup": "youtube_analytics_api"}),
            (ga.AnalyticsError("youtube_analytics_denied", ["forbidden"]),
             {"status": "unavailable", "error_code": "youtube_analytics_denied"}),
            (ga.AnalyticsError("youtube_analytics_failed"), {"status": "unavailable", "error_code": "youtube_analytics_failed"}),
            (httpx.ConnectTimeout("https://secret.example/token"), {"status": "unavailable", "error_code": "youtube_unreachable"}),
        ]
        for error, expected in cases:
            self.fetch.side_effect = error
            with self.assertLogs("control_api.main", level="WARNING") as logs:
                self.assertEqual(self.platforms()["platforms"]["youtube"], expected)
            self.assertNotIn("secret.example", "\n".join(logs.output))

    def test_a_database_failure_is_a_plain_503(self):
        self.db.table.return_value.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.side_effect = RuntimeError("db down")
        with self.assertLogs("control_api.main", level="ERROR"):
            response = self.client.get(ROUTE)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("db down", response.text)


class AnalyticsScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1] / "control_api"
        cls.root = root.parent
        cls.html = (root / "dashboard.html").read_text(encoding="utf-8")
        cls.app = (root / "static" / "js" / "app.js").read_text(encoding="utf-8")
        cls.screen = (root / "static" / "js" / "studio_analytics.js").read_text(encoding="utf-8")
        cls.css = (root / "static" / "css" / "analytics.css").read_text(encoding="utf-8")

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the analytics runtime tests")
    def test_the_screens_helpers_pass_their_runtime_checks(self):
        result = subprocess.run(
            [shutil.which("node"), str(Path(__file__).with_name("analytics_runtime_test.js"))],
            cwd=self.root, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_ANALYTICS_RUNTIME_TESTS_OK", result.stdout)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the account figures runtime tests")
    def test_account_figures_are_asked_once_more_with_the_current_session(self):
        result = subprocess.run(
            [shutil.which("node"), str(Path(__file__).with_name("account_figures_runtime_test.js"))],
            cwd=self.root, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_ACCOUNT_FIGURES_RUNTIME_TESTS_OK", result.stdout)
        self.assertIn("fetchWithCurrentSession('/api/v1/youtube/channel',token,epoch)", self.app)
        self.assertIn("fetchWithCurrentSession('/api/v1/platform-stats',token,epoch)", self.app)

    def test_the_screen_is_a_destination_with_its_own_section_and_assets(self):
        self.assertIn('<a data-workspace-link data-workspace="analytics" href="#analytics"><span>▥</span>التحليلات</a>', self.html)
        self.assertIn('<a data-workspace-link data-workspace="analytics" href="#analytics">التحليلات</a>', self.html)
        self.assertEqual(self.html.count('<section id="analytics" class="workspace-section hidden">'), 1)
        self.assertEqual(re.findall(r'data-analytics-days="(\d+)" aria-pressed="(true|false)"', self.html),
                         [("7", "false"), ("28", "true"), ("90", "false")])
        self.assertIn('<div id="analyticsBody" aria-live="polite">', self.html)
        self.assertIn('href="/static/css/analytics.css?v=1"', self.html)
        self.assertIn('src="/static/js/app.js?v=37"', self.html)
        self.assertLess(self.html.index("app.js?v=37"), self.html.index('src="/static/js/studio_analytics.js?v=3"'))
        self.assertIn("'contentLibrary','analytics','calendar'", self.app)
        self.assertIn("analytics:'التحليلات'", self.app)
        self.assertEqual(sorted(str(days) for days in ga.ALLOWED_DAYS), sorted(["7", "28", "90"]))

    def test_the_page_tells_the_screen_when_it_opens_and_when_the_session_ends(self):
        self.assertIn("new CustomEvent('htstudio:workspace',{detail:{id:target,authenticated:authState==='authenticated'}})", self.app)
        self.assertIn("function clearDashboardData(){dashboardDataCleared=true;verificationRequestSequence++;"
                      "try{document.dispatchEvent(new CustomEvent('htstudio:session-cleared'))}catch(_){}", self.app)
        self.assertIn("document.addEventListener('htstudio:workspace'", self.screen)
        self.assertIn("document.addEventListener('htstudio:session-cleared', reset)", self.screen)
        self.assertIn("cache.clear();", self.screen)

    def test_platform_text_never_becomes_markup_and_requests_use_the_shared_client(self):
        for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "fetch("):
            self.assertNotIn(risky, self.screen)
        self.assertIn("window.HTStudioComposer.requestApi(ROUTE + '?days=' + wanted)", self.screen)
        self.assertIn("link.rel = 'noopener noreferrer';", self.screen)
        self.assertIn("'https://youtu.be/' + encodeURIComponent(video.video_id)", self.screen)
        self.assertNotRegex(self.screen, r"localStorage|sessionStorage")

    def test_the_layout_keeps_five_bottom_destinations_and_one_leading_number(self):
        mobile = self.css[self.css.index("@media (max-width: 680px)"):]
        self.assertIn('.primary-nav a[data-workspace="analytics"] { display: none !important; }', mobile)
        self.assertIn(".analytics-kpi.is-hero .analytics-kpi-value { font-size: 48px;", self.css)
        self.assertEqual(len(re.findall(r",\s*true,?\s*\)", self.screen)), 1, "exactly one leading number")
        value_rule = re.search(r"\.analytics-kpi-value \{[^}]*\}", self.css).group(0)
        self.assertNotIn("tabular-nums", value_rule)
        self.assertIn(".analytics-table td.analytics-number,\n.analytics-rate-value { font-variant-numeric: tabular-nums; }", self.css)


if __name__ == "__main__":
    unittest.main()
