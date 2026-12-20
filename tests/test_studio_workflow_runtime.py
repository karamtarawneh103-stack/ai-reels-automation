import shutil
import subprocess
import unittest
from pathlib import Path


class StudioWorkflowRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for browser workflow runtime tests")
    def test_race_conditions_and_retry_safety(self):
        script = Path(__file__).with_name("studio_workflow_runtime_test.js")
        result = subprocess.run([shutil.which("node"), str(script)], capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("STUDIO_WORKFLOW_RUNTIME_RACE_AND_RETRY_TESTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
