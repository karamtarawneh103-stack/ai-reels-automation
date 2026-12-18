import shutil
import subprocess
import unittest
from pathlib import Path


class CarouselRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for carousel runtime tests")
    def test_carousel_navigation_pause_reduced_motion_and_auth_transition(self):
        script = Path(__file__).with_name("carousel_runtime_test.js")
        result = subprocess.run([shutil.which("node"), str(script)], capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_CAROUSEL_RUNTIME_ACCESSIBILITY_TESTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
