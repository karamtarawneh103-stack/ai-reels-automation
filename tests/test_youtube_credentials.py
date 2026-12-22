from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from workers.youtube_credentials import (
    YOUTUBE_UPLOAD_SCOPE,
    YouTubeCredentialError,
    load_youtube_credential,
)

OWNER = "00000000-0000-4000-8000-000000000001"


class FakeVault:
    def decrypt(self, value):
        return "plain:" + value

    def encrypt(self, value):
        return "encrypted:" + value


class FakeRepository:
    def __init__(self, row):
        self.row = dict(row)
        self.updates = []

    def get_youtube_credentials(self, owner):
        assert owner == OWNER
        return [dict(self.row)]

    def update_youtube_credentials(self, owner, connection_id, **kwargs):
        self.updates.append((owner, connection_id, kwargs))
        self.row.update(kwargs)
        return True


def connection(expiry):
    return {
        "id": "connection-1",
        "platform": "youtube",
        "external_account_id": "UC-channel",
        "account_name": "HT STUDIO DESIGN",
        "connection_status": "connected",
        "access_token_ciphertext": "access-cipher",
        "refresh_token_ciphertext": "refresh-cipher",
        "token_expires_at": expiry,
        "granted_scopes": [YOUTUBE_UPLOAD_SCOPE],
    }


class YouTubeWorkerCredentialTests(unittest.TestCase):
    def test_loads_owner_scoped_encrypted_youtube_token_without_refresh(self):
        repo = FakeRepository(connection((datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()))
        credential = load_youtube_credential(repo, OWNER, allowed_owner_ids=[OWNER], vault=FakeVault())
        self.assertEqual(credential.access_token, "plain:access-cipher")
        self.assertEqual(credential.external_account_id, "UC-channel")
        self.assertEqual(repo.updates, [])
        self.assertNotIn("plain:access-cipher", repr(credential))

    def test_expired_token_is_refreshed_encrypted_and_persisted(self):
        repo = FakeRepository(connection("2020-01-01T00:00:00+00:00"))
        refreshed = {
            "access_token": "fresh-access",
            "token_expires_at": "2099-01-01T00:00:00+00:00",
        }
        with patch("workers.youtube_credentials.load_provider_config", return_value=object()) as config, patch(
            "workers.youtube_credentials.refresh_youtube_access_token",
            new=AsyncMock(return_value=refreshed),
        ) as refresh:
            credential = load_youtube_credential(
                repo, OWNER, allowed_owner_ids=[OWNER], vault=FakeVault()
            )
        config.assert_called_once_with("youtube")
        refresh.assert_awaited_once()
        self.assertEqual(credential.access_token, "fresh-access")
        self.assertEqual(repo.updates[0][0:2], (OWNER, "connection-1"))
        self.assertEqual(repo.updates[0][2]["access_token_ciphertext"], "encrypted:fresh-access")
        self.assertEqual(repo.updates[0][2]["token_expires_at"], refreshed["token_expires_at"])

    def test_missing_upload_scope_fails_closed(self):
        row = connection("2099-01-01T00:00:00+00:00")
        row["granted_scopes"] = ["openid"]
        with self.assertRaises(YouTubeCredentialError) as raised:
            load_youtube_credential(FakeRepository(row), OWNER, allowed_owner_ids=[OWNER], vault=FakeVault())
        self.assertEqual(raised.exception.error_code, "youtube_upload_scope_missing")

    def test_owner_mismatch_fails_before_repository_read(self):
        class NoReadRepository:
            def get_youtube_credentials(self, _owner):
                raise AssertionError("must not read another owner's credentials")
        with self.assertRaises(YouTubeCredentialError) as raised:
            load_youtube_credential(
                NoReadRepository(), OWNER,
                allowed_owner_ids=["11111111-1111-4111-8111-111111111111"],
                vault=FakeVault(),
            )
        self.assertEqual(raised.exception.error_code, "owner_not_allowed")


if __name__ == "__main__":
    unittest.main()
