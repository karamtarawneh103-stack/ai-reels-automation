import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class StudioDraftsRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for studio drafts runtime tests")
    def test_studio_drafts_media_asset_id_persistence_and_owner_isolation(self):
        script = Path(__file__).with_name("studio_drafts_runtime_test.js")
        result = subprocess.run(
            [shutil.which("node"), str(script)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("HT_STUDIO_DRAFT_MEDIA_ASSET_ID_PERSISTENCE_TESTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
