"""The approval card shows what is being approved and hides the simulation button on a LIVE schedule."""
import json
import subprocess
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_JS = ROOT / "control_api" / "static" / "js" / "studio_workflow.js"


def _run_helpers(expression: str) -> object:
    source = WORKFLOW_JS.read_text(encoding="utf-8")
    start = source.index("function approvalPreviewText(")
    end = source.index("function renderQueue(state){")
    script = source[start:end] + "\nprocess.stdout.write(JSON.stringify(" + expression + "));"
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


class ApprovalCardReviewTests(unittest.TestCase):
    def test_preview_uses_the_platform_text_then_the_master_text(self) -> None:
        result = _run_helpers(textwrap.dedent("""
            [
              approvalPreviewText({payload:{master_text:'النص العام',variants:{facebook:{message:'نص فيسبوك'}}}},['facebook']),
              approvalPreviewText({payload:{master_text:'النص العام',variants:{instagram:{caption:'وصف إنستغرام'}}}},['instagram']),
              approvalPreviewText({payload:{master_text:'النص العام',variants:{}}},['facebook']),
              approvalPreviewText(null,['facebook']),
              approvalPreviewText({payload:{master_text:'ن'.repeat(400)}},['facebook']).length
            ]
        """))
        self.assertEqual(result[:4], ["نص فيسبوك", "وصف إنستغرام", "النص العام", ""])
        self.assertEqual(result[4], 321)

    def test_media_note_names_the_attachment(self) -> None:
        result = _run_helpers(textwrap.dedent("""
            [
              approvalMediaNote({payload:{media:{media_type:'video',duration_sec:17.93}}}),
              approvalMediaNote({payload:{media:{media_type:'image'}}}),
              approvalMediaNote({payload:{media:{media_type:'none'}}}),
              approvalMediaNote(null)
            ]
        """))
        self.assertEqual(result, ["مرفق: فيديو · 18 ث", "مرفق: صورة", "", ""])

    def test_simulation_button_is_not_offered_on_a_live_schedule(self) -> None:
        # Completing a manual dry run cancels the queued publish job (complete_studio_dry_run),
        # so on a LIVE schedule the approved card explains the publish instead of offering it.
        source = WORKFLOW_JS.read_text(encoding="utf-8")
        live_branch = "record.status==='approved'&&!changed&&!scheduleExpired&&scheduleModeForPlatforms(record.target_platforms)==='live'"
        self.assertIn(live_branch, source)
        self.assertLess(source.index(live_branch), source.index("Dry Run \\u0622\\u0645\\u0646"))
        self.assertIn("approval-live-note", source)

    def test_top_bar_links_to_pending_approvals_only_while_some_wait(self) -> None:
        html = (ROOT / "control_api" / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn('<a id="pendingApprovalsPill" class="approval-pill" data-workspace-link data-workspace="queue" href="#queue" hidden></a>', html)
        source = WORKFLOW_JS.read_text(encoding="utf-8")
        start = source.index("function updatePendingApprovalsPill(")
        end = source.index("function clearUI(){")
        script = (
            "const pill={textContent:'',hidden:true};const $=id=>id==='pendingApprovalsPill'?pill:null;\n"
            + source[start:end]
            + "\nconst out=[];for(const n of [0,1,2,3,11,0]){updatePendingApprovalsPill(n);out.push([pill.hidden,pill.textContent])}"
            + "process.stdout.write(JSON.stringify(out));"
        )
        done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(json.loads(done.stdout), [
            [True, ""],
            [False, "منشور واحد بانتظار موافقتك"],
            [False, "منشوران بانتظار موافقتك"],
            [False, "3 منشورات بانتظار موافقتك"],
            [False, "11 منشوراً بانتظار موافقتك"],
            [True, ""],
        ])
        self.assertIn("function clearUI(){updatePendingApprovalsPill(0);", source)


if __name__ == "__main__":
    unittest.main()
