import shutil
import subprocess
import unittest
from pathlib import Path


class LivePublishRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for live publish runtime tests")
    def test_publish_now_retry_and_idempotency_decisions(self):
        script = Path(__file__).with_name("live_publish_runtime_test.js")
        result = subprocess.run(
            [shutil.which("node"), str(script)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_LIVE_PUBLISH_DECISION_TESTS_OK", result.stdout)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for studio editor runtime tests")
    def test_master_text_mirroring_and_derived_titles(self):
        script = Path(__file__).with_name("studio_master_text_runtime_test.js")
        result = subprocess.run(
            [shutil.which("node"), str(script)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_MASTER_TEXT_RUNTIME_TESTS_OK", result.stdout)


    @unittest.skipUnless(shutil.which("node"), "Node.js is required for media fit runtime tests")
    def test_media_facts_and_platform_fit(self):
        script = Path(__file__).with_name("media_fit_runtime_test.js")
        result = subprocess.run(
            [shutil.which("node"), str(script)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_MEDIA_FIT_TESTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
