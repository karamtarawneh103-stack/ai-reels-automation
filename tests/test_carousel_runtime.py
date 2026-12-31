import shutil
import subprocess
import unittest
from pathlib import Path


class AuthOrbitalTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for auth orbital tests")
    def test_auth_orbital_structure_continuous_orbit_and_reduced_motion(self):
        script = Path(__file__).with_name("carousel_runtime_test.js")
        result = subprocess.run([shutil.which("node"), str(script)], capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_AUTH_ORBITAL_TESTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
