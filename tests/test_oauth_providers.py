import unittest
from urllib.parse import parse_qs, urlparse
from unittest.mock import AsyncMock, MagicMock

import httpx

from control_api.oauth_providers import (
    OAuthProviderConfig,
    build_authorization_url,
    exchange_authorization_code,
    load_provider_config,
)


class OAuthProviderTests(unittest.TestCase):
    def test_google_config_requires_all_server_settings(self):
        with self.assertRaises(RuntimeError):
            load_provider_config("youtube", {})
        config = load_provider_config("youtube", {
            "GOOGLE_OAUTH_CLIENT_ID": "google-client",
            "GOOGLE_OAUTH_CLIENT_SECRET": "google-secret",
            "GOOGLE_OAUTH_REDIRECT_URI": "https://studio.example.com/oauth/google/callback",
        })
        self.assertEqual(config.platform, "youtube")

    def test_meta_config_requires_version_and_redirect(self):
        with self.assertRaises(RuntimeError):
            load_provider_config("facebook", {
                "META_OAUTH_CLIENT_ID": "meta-client",
                "META_OAUTH_CLIENT_SECRET": "meta-secret",
                "META_OAUTH_REDIRECT_URI": "https://studio.example.com/oauth/meta/callback",
            })
        config = load_provider_config("instagram", {
            "META_OAUTH_CLIENT_ID": "meta-client",
            "META_OAUTH_CLIENT_SECRET": "meta-secret",
            "META_INSTAGRAM_OAUTH_REDIRECT_URI": "https://studio.example.com/oauth/instagram/callback",
            "META_GRAPH_VERSION": "v27.0",
            "META_INSTAGRAM_CONFIG_ID": "1469575472040483",
        })
        self.assertEqual(config.graph_version, "v27.0")
        self.assertEqual(config.config_id, "1469575472040483")

    def test_google_authorization_url_uses_readonly_scope_and_exact_state(self):
        config = OAuthProviderConfig(
            "youtube", "client", "secret",
            "https://studio.example.com/oauth/google/callback",
        )
        parsed = urlparse(build_authorization_url(config, state="s" * 43))
        params = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "accounts.google.com")
        self.assertEqual(params["state"], ["s" * 43])
        self.assertEqual(params["redirect_uri"], [config.redirect_uri])
        self.assertEqual(set(params["scope"][0].split()), {
            "https://www.googleapis.com/auth/youtube.readonly",
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/yt-analytics.readonly",
        })
        self.assertEqual(params["access_type"], ["offline"])
        self.assertEqual(params["prompt"], ["consent"])

    def test_meta_authorization_url_requests_required_publish_scopes(self):
        config = OAuthProviderConfig(
            "facebook", "client", "secret",
            "https://studio.example.com/oauth/meta/callback", "v27.0",
        )
        parsed = urlparse(build_authorization_url(config, state="s" * 43))
        params = parse_qs(parsed.query)
        self.assertEqual(set(params["scope"][0].split(",")), {"pages_show_list", "pages_read_engagement", "pages_manage_posts", "pages_manage_engagement", "read_insights"})
        self.assertIn("pages_manage_posts", params["scope"][0])

    def test_instagram_unified_login_uses_meta_configuration_id(self):
        config = OAuthProviderConfig(
            "instagram", "client", "secret",
            "https://studio.example.com/oauth/instagram/callback", "v27.0",
            "1469575472040483",
        )
        parsed = urlparse(build_authorization_url(config, state="s" * 43))
        params = parse_qs(parsed.query)
        self.assertEqual(params["config_id"], ["1469575472040483"])
        self.assertEqual(params["redirect_uri"], [config.redirect_uri])
        self.assertEqual(params["state"], ["s" * 43])
        self.assertEqual(params["prompt"], ["login"])
        self.assertNotIn("scope", params)

    def test_instagram_config_requires_unified_login_configuration_id(self):
        with self.assertRaises(RuntimeError):
            load_provider_config("instagram", {
                "META_OAUTH_CLIENT_ID": "meta-client",
                "META_OAUTH_CLIENT_SECRET": "meta-secret",
                "META_INSTAGRAM_OAUTH_REDIRECT_URI": "https://studio.example.com/oauth/instagram/callback",
                "META_GRAPH_VERSION": "v27.0",
            })

    def test_google_code_exchange_returns_only_whitelisted_fields(self):
        config = OAuthProviderConfig(
            "youtube", "client", "secret",
            "https://studio.example.com/oauth/google/callback",
        )
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "access_token": "access-secret",
            "refresh_token": "refresh-secret",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": "youtube.readonly",
            "id_token": "must-not-return",
            "extra": "must-not-return",
        }
        client = MagicMock()
        client.post = AsyncMock(return_value=response)
        import asyncio
        result = asyncio.run(exchange_authorization_code(config, code="one-time-code", client=client))
        self.assertEqual(result["access_token"], "access-secret")
        self.assertNotIn("id_token", result)
        self.assertNotIn("extra", result)
        self.assertEqual(client.post.call_args.args[0], "https://oauth2.googleapis.com/token")

    def test_provider_error_does_not_echo_response_body(self):
        config = OAuthProviderConfig(
            "youtube", "client", "secret",
            "https://studio.example.com/oauth/google/callback",
        )
        response = MagicMock()
        response.status_code = 400
        client = MagicMock()
        client.post = AsyncMock(return_value=response)
        import asyncio
        with self.assertRaisesRegex(RuntimeError, "rejected"):
            asyncio.run(exchange_authorization_code(config, code="bad-code", client=client))

    def test_unknown_platform_is_rejected(self):
        with self.assertRaises(ValueError):
            load_provider_config("threads", {})


if __name__ == "__main__":
    unittest.main()
