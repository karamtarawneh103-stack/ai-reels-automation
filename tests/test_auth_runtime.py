import shutil
import subprocess
import unittest
from pathlib import Path


class AuthRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for browser auth runtime tests")
    def test_recovery_epoch_logout_and_reset_guards(self):
        script = Path(__file__).with_name("auth_runtime_test.js")
        result = subprocess.run([shutil.which("node"), str(script)], capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_AUTH_RUNTIME_RECOVERY_EPOCH_LOGOUT_TESTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
