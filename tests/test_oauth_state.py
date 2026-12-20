import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, call

from control_api.oauth_state import (
    consume_oauth_state,
    hash_oauth_state,
    issue_oauth_state,
    validate_redirect_uri,
)


class OAuthStateTests(unittest.TestCase):
    def test_hash_is_sha256_and_does_not_equal_raw_state(self):
        raw = "a" * 43
        digest = hash_oauth_state(raw)
        self.assertEqual(len(digest), 64)
        self.assertNotEqual(digest, raw)

    def test_redirect_uri_requires_https(self):
        with self.assertRaises(ValueError):
            validate_redirect_uri("http://example.com/oauth/callback")
        with self.assertRaises(ValueError):
            validate_redirect_uri("https://user:pass@example.com/callback")
        self.assertEqual(
            validate_redirect_uri("https://studio.example.com/oauth/callback"),
            "https://studio.example.com/oauth/callback",
        )

    def test_issue_persists_only_hash_and_binds_owner_provider_and_callback(self):
        client = MagicMock()
        query = client.table.return_value
        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        issued = issue_oauth_state(
            client,
            owner_user_id="owner-1",
            platform="youtube",
            redirect_uri="https://studio.example.com/oauth/youtube/callback",
            now=now,
        )
        payload = query.insert.call_args.args[0]
        self.assertNotIn("state", payload)
        self.assertEqual(payload["owner_user_id"], "owner-1")
        self.assertEqual(payload["platform"], "youtube")
        self.assertEqual(len(payload["state_hash"]), 64)
        self.assertEqual(len(issued["state"]) >= 32, True)

    def test_consume_uses_atomic_single_use_filters(self):
        client = MagicMock()
        query = client.table.return_value
        query.update.return_value = query
        query.eq.return_value = query
        query.is_.return_value = query
        query.gt.return_value = query
        query.select.return_value = query
        query.execute.return_value = SimpleNamespace(data=[{
            "owner_user_id": "owner-1",
            "platform": "facebook",
            "redirect_uri": "https://studio.example.com/oauth/meta/callback",
            "expires_at": "2026-12-17T12:10:00+00:00",
        }])
        now = datetime(2026, 12, 17, 12, 1, tzinfo=timezone.utc)
        result = consume_oauth_state(
            client,
            state="s" * 43,
            owner_user_id="owner-1",
            platform="facebook",
            redirect_uri="https://studio.example.com/oauth/meta/callback",
            now=now,
        )
        self.assertIsNotNone(result)
        query.is_.assert_called_once_with("consumed_at", "null")
        query.gt.assert_called_once_with("expires_at", now.isoformat())
        self.assertEqual(query.update.call_args.args[0].keys(), {"consumed_at"})

    def test_consume_rejects_replay_expiry_or_mismatch_when_no_row_updated(self):
        client = MagicMock()
        query = client.table.return_value
        query.update.return_value = query
        query.eq.return_value = query
        query.is_.return_value = query
        query.gt.return_value = query
        query.select.return_value = query
        query.execute.return_value = SimpleNamespace(data=[])
        result = consume_oauth_state(
            client,
            state="s" * 43,
            owner_user_id="owner-1",
            platform="instagram",
            redirect_uri="https://studio.example.com/oauth/instagram/callback",
        )
        self.assertIsNone(result)

    def test_issue_rejects_unknown_platform_and_short_ttl(self):
        client = MagicMock()
        with self.assertRaises(ValueError):
            issue_oauth_state(
                client, owner_user_id="owner-1", platform="threads",
                redirect_uri="https://studio.example.com/callback",
            )
        with self.assertRaises(ValueError):
            issue_oauth_state(
                client, owner_user_id="owner-1", platform="youtube",
                redirect_uri="https://studio.example.com/callback", ttl_seconds=30,
            )


if __name__ == "__main__":
    unittest.main()
