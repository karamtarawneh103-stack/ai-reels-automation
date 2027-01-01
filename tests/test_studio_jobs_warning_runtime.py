import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class StudioJobsWarningRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for studio job warning runtime tests")
    def test_studio_job_warning_messages_and_published_with_warning_display(self):
        script = Path(__file__).with_name("studio_jobs_warning_runtime_test.js")
        result = subprocess.run(
            [shutil.which("node"), str(script)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("STUDIO_JOB_WARNING_RUNTIME_TESTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
