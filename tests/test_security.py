import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from control_api.main import app
from control_api.security import SlidingWindowRateLimiter, rate_limit_rule_for_request


class SecurityHeaderTests(unittest.TestCase):
    def test_dashboard_receives_csp_and_baseline_security_headers(self):
        with TestClient(app) as client:
            response = client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(response.headers.get("x-frame-options"), "DENY")
        self.assertEqual(response.headers.get("referrer-policy"), "strict-origin-when-cross-origin")

        csp = response.headers.get("content-security-policy", "")
        self.assertIn("default-src 'self'", csp)
        self.assertIn("script-src 'self'", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("https://tegpimletlqpubxkzqap.supabase.co", csp)
        self.assertIn("https://fonts.googleapis.com", csp)
        script_policy = next(item for item in csp.split(";") if item.strip().startswith("script-src"))
        self.assertNotIn("unsafe-inline", script_policy)

    def test_hsts_is_sent_only_for_https_requests(self):
        with TestClient(app, base_url="http://ht-studio.test") as client:
            http_response = client.get("/")
        with TestClient(app, base_url="https://ht-studio.test") as client:
            https_response = client.get("/")

        self.assertNotIn("strict-transport-security", http_response.headers)
        self.assertEqual(
            https_response.headers.get("strict-transport-security"),
            "max-age=31536000; includeSubDomains",
        )


class RateLimitPolicyTests(unittest.TestCase):
    def test_sensitive_write_routes_have_explicit_policies(self):
        self.assertEqual(
            rate_limit_rule_for_request("POST", "/api/v1/oauth/youtube/start").name,
            "oauth_start",
        )
        self.assertEqual(
            rate_limit_rule_for_request("POST", "/api/v1/studio/publish-now").name,
            "publish_now",
        )
        self.assertEqual(
            rate_limit_rule_for_request("POST", "/api/v1/studio/media/upload-url").name,
            "media_upload_url",
        )
        self.assertEqual(
            rate_limit_rule_for_request("POST", "/api/v1/studio/media/asset-123/complete").name,
            "media_upload_complete",
        )
        self.assertIsNone(rate_limit_rule_for_request("GET", "/api/v1/studio/publish-now"))
        self.assertIsNone(rate_limit_rule_for_request("GET", "/api/v1/studio/media"))

    def test_sliding_window_blocks_and_recovers_after_window(self):
        now = [100.0]
        limiter = SlidingWindowRateLimiter(clock=lambda: now[0])

        self.assertTrue(limiter.check("publish:owner-ip", limit=2, window_seconds=60).allowed)
        self.assertTrue(limiter.check("publish:owner-ip", limit=2, window_seconds=60).allowed)
        blocked = limiter.check("publish:owner-ip", limit=2, window_seconds=60)
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.remaining, 0)
        self.assertEqual(blocked.retry_after, 60)

        now[0] += 60
        self.assertTrue(limiter.check("publish:owner-ip", limit=2, window_seconds=60).allowed)

    def test_cleanup_preserves_each_route_window(self):
        now = [100.0]
        limiter = SlidingWindowRateLimiter(clock=lambda: now[0], cleanup_interval=10)

        for _ in range(10):
            self.assertTrue(limiter.check("oauth:owner-ip", limit=10, window_seconds=600).allowed)

        now[0] += 61
        self.assertTrue(limiter.check("publish:owner-ip", limit=5, window_seconds=60).allowed)

        oauth_result = limiter.check("oauth:owner-ip", limit=10, window_seconds=600)
        self.assertFalse(oauth_result.allowed)
        self.assertEqual(oauth_result.retry_after, 539)

    def test_oauth_start_is_throttled_before_endpoint_authentication(self):
        limiter = SlidingWindowRateLimiter()
        with patch("control_api.main._rate_limiter", limiter):
            with TestClient(app, raise_server_exceptions=False) as client:
                responses = [
                    client.post("/api/v1/oauth/youtube/start")
                    for _ in range(11)
                ]

        self.assertTrue(all(response.status_code != 429 for response in responses[:10]))
        self.assertEqual(responses[-1].status_code, 429)
        self.assertEqual(responses[-1].headers.get("x-ratelimit-limit"), "10")
        self.assertGreaterEqual(int(responses[-1].headers.get("retry-after", "0")), 1)
        self.assertEqual(responses[-1].json().get("error_code"), "rate_limit_exceeded")


if __name__ == "__main__":
    unittest.main()
