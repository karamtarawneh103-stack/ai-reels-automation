from __future__ import annotations

import logging
import os
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone

from workers.meta_credentials import (
    MetaCredentialError,
    load_meta_credentials,
)


OWNER = "00000000-0000-4000-8000-000000000001"
SECRET = "never-log-this-access-token"


class FakeRepository:
    def __init__(self, rows=None, error=None):
        self.rows = list(rows or [])
        self.error = error
        self.calls = []

    def list_meta_credentials(self, owner_user_id, platforms):
        self.calls.append((owner_user_id, tuple(platforms)))
        if self.error:
            raise self.error
        return list(self.rows)


class FakeVault:
    def __init__(self, error=None):
        self.error = error
        self.seen = []

    def decrypt(self, ciphertext):
        self.seen.append(ciphertext)
        if self.error:
            raise self.error
        return SECRET


def row(platform, account_id, scopes=None, **overrides):
    value = {
        "platform": platform,
        "external_account_id": account_id,
        "account_name": "Facebook Page Test" if platform == "facebook" else "Instagram Account Test",
        "connection_status": "connected",
        "access_token_ciphertext": "opaque-ciphertext",
        "granted_scopes": list(scopes or []),
        "token_expires_at": None,
    }
    value.update(overrides)
    return value


class MetaCredentialTests(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.rows = [
            row("facebook", "fb-page-test-1", ["pages_manage_posts", "pages_manage_engagement"]),
            row("instagram", "ig-account-test-1", ["instagram_basic", "instagram_content_publish"]),
        ]
        self.repo = FakeRepository(self.rows)
        self.vault = FakeVault()

    def test_loads_only_connected_facebook_and_instagram(self):
        credentials = load_meta_credentials(self.repo, OWNER, vault=self.vault)
        self.assertEqual(set(credentials), {"facebook", "instagram"})
        self.assertEqual(credentials["facebook"].external_account_id, "fb-page-test-1")
        self.assertEqual(credentials["facebook"].access_token, SECRET)
        self.assertEqual(self.repo.calls[0][0], OWNER)
        self.assertEqual(set(self.repo.calls[0][1]), {"facebook", "instagram"})

    def test_token_is_redacted_from_repr_and_str(self):
        credentials = load_meta_credentials(self.repo, OWNER, vault=self.vault)
        for credential in credentials.values():
            self.assertNotIn(SECRET, repr(credential))
            self.assertNotIn(SECRET, str(credential))
            self.assertIn("[REDACTED]", repr(credential))
            self.assertEqual(credential.to_safe_dict()["access_token"], "[REDACTED]")
        self.assertNotIn(SECRET, repr(credentials))

    def test_token_is_redacted_when_credential_is_logged(self):
        credential = load_meta_credentials(
            self.repo, OWNER, vault=self.vault, platforms=("facebook",)
        )["facebook"]
        with self.assertLogs("workers.meta_credentials", level="INFO") as captured:
            logging.getLogger("workers.meta_credentials").info("credential=%s", credential)
        output = "\\n".join(captured.output)
        self.assertNotIn(SECRET, output)
        self.assertIn("[REDACTED]", output)

    def test_multiple_connected_facebook_accounts_are_rejected(self):
        self.repo.rows.append(row(
            "facebook", "fb-page-test-2",
            ["pages_manage_posts", "pages_manage_engagement"],
        ))
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(self.repo, OWNER, vault=self.vault)
        self.assertEqual(caught.exception.error_code, "ambiguous_connection")
        self.assertEqual(caught.exception.platform, "facebook")

    def test_disconnected_rows_are_never_returned(self):
        self.repo.rows[0]["connection_status"] = "revoked"
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(self.repo, OWNER, vault=self.vault)
        self.assertEqual(caught.exception.error_code, "connected_account_unavailable")

    def test_instagram_basic_and_publish_permissions_are_required(self):
        self.repo.rows[1]["granted_scopes"] = ["instagram_content_publish"]
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(self.repo, OWNER, vault=self.vault)
        self.assertEqual(caught.exception.error_code, "missing_publish_permission")
        self.assertEqual(caught.exception.platform, "instagram")

    def test_facebook_post_and_comment_permissions_are_required(self):
        self.repo.rows[0]["granted_scopes"] = ["pages_manage_posts"]
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(
                self.repo, OWNER, vault=self.vault, platforms=("facebook",)
            )
        self.assertEqual(caught.exception.error_code, "missing_publish_permission")
        self.assertEqual(caught.exception.platform, "facebook")

    def test_expired_token_fails_closed(self):
        self.repo.rows[0]["token_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(minutes=1)
        ).isoformat()
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(
                self.repo, OWNER, vault=self.vault,
                platforms=("facebook",), now=datetime.now(timezone.utc),
            )
        self.assertEqual(caught.exception.error_code, "token_expired")

    def test_token_expiring_within_safety_buffer_fails_closed(self):
        self.repo.rows[0]["token_expires_at"] = (
            datetime.now(timezone.utc) + timedelta(seconds=30)
        ).isoformat()
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(
                self.repo, OWNER, vault=self.vault,
                platforms=("facebook",), now=datetime.now(timezone.utc),
            )
        self.assertEqual(caught.exception.error_code, "token_expired")

    def test_youtube_is_not_a_supported_credential_platform(self):
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(
                self.repo, OWNER, vault=self.vault, platforms=("youtube",)
            )
        self.assertEqual(caught.exception.error_code, "unsupported_platform")

    def test_decryption_failure_is_sanitized(self):
        vault = FakeVault(error=ValueError("ciphertext SECRET raw token"))
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(self.repo, OWNER, vault=vault)
        self.assertEqual(caught.exception.error_code, "token_decryption_failed")
        self.assertNotIn("ciphertext", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))

    def test_repository_failure_is_sanitized(self):
        repo = FakeRepository(error=RuntimeError("SUPABASE_SERVICE_KEY=secret"))
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(repo, OWNER, vault=self.vault)
        self.assertEqual(caught.exception.error_code, "credential_repository_error")
        self.assertNotIn("secret", str(caught.exception))

    def test_invalid_owner_id_is_rejected_before_repository_access(self):
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(self.repo, "not-a-uuid", vault=self.vault)
        self.assertEqual(caught.exception.error_code, "invalid_owner_id")
        self.assertEqual(self.repo.calls, [])

    def test_owner_must_be_in_configured_allowlist(self):
        with self.assertRaises(MetaCredentialError) as caught:
            load_meta_credentials(
                self.repo, OWNER, vault=self.vault,
                allowed_owner_ids=("11111111-1111-4111-8111-111111111111",),
            )
        self.assertEqual(caught.exception.error_code, "owner_not_allowed")
        self.assertEqual(self.repo.calls, [])

    def test_missing_owner_allowlist_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MetaCredentialError) as caught:
                load_meta_credentials(self.repo, OWNER, vault=self.vault)
        self.assertEqual(caught.exception.error_code, "owner_allowlist_missing")
        self.assertEqual(self.repo.calls, [])



if __name__ == "__main__":
    unittest.main()
