from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from workers.readiness import check_environment
from workers.runner import main


OWNER = "00000000-0000-4000-8000-000000000001"


def valid_environment():
    return {
        "SUPABASE_URL": "https://example-project.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": "test-service-role-secret",
        "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
        "GEMINI_API_KEY": "test-gemini-secret",
        "HT_STUDIO_ALLOWED_USER_IDS": OWNER,
        "VIDEO_ENGINE": "wikimedia",
    }


class ReadinessTests(unittest.TestCase):
    def test_valid_environment_passes_without_disclosing_values(self):
        env = valid_environment()
        result = check_environment(env)
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertTrue(result["ok"])
        self.assertTrue(all(result["checks"].values()))
        self.assertEqual(result["error_codes"], [])
        for secret_or_identifier in (
            env["SUPABASE_SERVICE_ROLE_KEY"],
            env["TOKEN_ENCRYPTION_KEY"],
            env["GEMINI_API_KEY"],
            OWNER,
        ):
            self.assertNotIn(secret_or_identifier, serialized)

    def test_missing_or_invalid_required_configuration_fails_closed(self):
        env = valid_environment()
        env.update({
            "SUPABASE_URL": "http://example-project.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "",
            "TOKEN_ENCRYPTION_KEY": "not-a-fernet-key",
            "GEMINI_API_KEY": "",
            "HT_STUDIO_ALLOWED_USER_IDS": "not-a-uuid",
        })
        result = check_environment(env)
        self.assertFalse(result["ok"])
        self.assertEqual(set(result["error_codes"]), {
            "supabase_url_must_be_https",
            "supabase_service_role_key_missing",
            "token_encryption_key_invalid",
            "gemini_api_key_missing",
            "owner_allowlist_must_contain_one_valid_uuid",
        })

    def test_owner_allowlist_requires_exactly_one_valid_uuid(self):
        env = valid_environment()
        env["HT_STUDIO_ALLOWED_USER_IDS"] = f"{OWNER},11111111-1111-4111-8111-111111111111"
        result = check_environment(env)
        self.assertFalse(result["checks"]["owner_allowlist_single_valid_uuid"])
        self.assertIn("owner_allowlist_must_contain_one_valid_uuid", result["error_codes"])

    def test_only_unset_or_wikimedia_video_engine_is_allowed(self):
        env = valid_environment()
        env["VIDEO_ENGINE"] = ""
        self.assertTrue(check_environment(env)["checks"]["video_engine_allowed"])
        env["VIDEO_ENGINE"] = "Wikimedia"
        self.assertTrue(check_environment(env)["checks"]["video_engine_allowed"])
        for forbidden in ("agnes", "pixabay", "pexels", "youtube", "other"):
            env["VIDEO_ENGINE"] = forbidden
            result = check_environment(env)
            self.assertFalse(result["checks"]["video_engine_allowed"])
            self.assertIn("video_engine_not_allowed", result["error_codes"])

    def test_invalid_supabase_url_authority_fails_without_echoing_url(self):
        env = valid_environment()
        env["SUPABASE_URL"] = "https://user:password@example.com:bad-port"
        result = check_environment(env)
        self.assertFalse(result["checks"]["supabase_url_https"])
        self.assertNotIn("user", json.dumps(result))
        self.assertNotIn("password", json.dumps(result))

    def test_runner_check_env_is_local_and_never_constructs_repository(self):
        env = valid_environment()
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=False):
            with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
                with contextlib.redirect_stdout(output):
                    code = main(
                        ["--check-env"],
                        repository_factory=lambda: self.fail("check-env must not access repository"),
                    )
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        self.assertNotIn(env["GEMINI_API_KEY"], output.getvalue())
        self.assertNotIn(env["SUPABASE_SERVICE_ROLE_KEY"], output.getvalue())
        self.assertNotIn(OWNER, output.getvalue())

    def test_runner_check_env_returns_two_when_configuration_is_invalid(self):
        env = valid_environment()
        env["TOKEN_ENCRYPTION_KEY"] = "invalid"
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=False):
            with contextlib.redirect_stdout(output):
                code = main(
                    ["--check-env"],
                    repository_factory=lambda: self.fail("check-env must not access repository"),
                )
        self.assertEqual(code, 2)
        result = json.loads(output.getvalue())
        self.assertFalse(result["ok"])
        self.assertIn("token_encryption_key_invalid", result["error_codes"])


if __name__ == "__main__":
    unittest.main()
