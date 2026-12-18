import shutil
import subprocess
import unittest
from pathlib import Path


class FooterRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for footer runtime tests")
    def test_back_to_top_avoids_footer_and_copy_toast_is_temporary(self):
        script = Path(__file__).with_name("footer_runtime_test.js")
        result = subprocess.run([shutil.which("node"), str(script)], capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_FOOTER_RUNTIME_NO_OVERLAP_TOAST_TESTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
