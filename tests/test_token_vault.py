import os
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from control_api.token_vault import TokenVault


class TokenVaultTests(unittest.TestCase):
    def test_requires_encryption_key(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "not configured"):
                TokenVault()

    def test_encrypts_and_decrypts_token(self):
        key = Fernet.generate_key().decode("ascii")
        vault = TokenVault(keys=[key])
        encrypted = vault.encrypt("sensitive-access-token")
        self.assertNotEqual(encrypted, "sensitive-access-token")
        self.assertEqual(vault.decrypt(encrypted), "sensitive-access-token")

    def test_rejects_empty_token(self):
        key = Fernet.generate_key().decode("ascii")
        vault = TokenVault(keys=[key])
        with self.assertRaises(ValueError):
            vault.encrypt("")

    def test_rejects_ciphertext_from_unknown_key(self):
        first = TokenVault(keys=[Fernet.generate_key().decode("ascii")])
        second = TokenVault(keys=[Fernet.generate_key().decode("ascii")])
        with self.assertRaisesRegex(ValueError, "decryption failed"):
            second.decrypt(first.encrypt("secret"))

    def test_fallback_key_can_be_rotated_to_primary(self):
        old_key = Fernet.generate_key().decode("ascii")
        new_key = Fernet.generate_key().decode("ascii")
        old_vault = TokenVault(keys=[old_key])
        encrypted_old = old_vault.encrypt("refresh-token")

        rotating_vault = TokenVault(keys=[new_key, old_key])
        encrypted_new = rotating_vault.rotate(encrypted_old)

        new_only_vault = TokenVault(keys=[new_key])
        self.assertEqual(new_only_vault.decrypt(encrypted_new), "refresh-token")
        with self.assertRaises(ValueError):
            new_only_vault.decrypt(encrypted_old)


if __name__ == "__main__":
    unittest.main()
