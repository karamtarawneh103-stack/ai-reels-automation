from __future__ import annotations

import contextlib
import io
import json
import os
import re
import socket
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

try:
    import yaml
except ImportError:  # PyYAML is optional in the application environment.
    yaml = None

from control_api.studio_models import PreflightReport, StudioPostPayload
from control_api.studio_repository import InMemoryStudioRepository
from workers.runner import (
    WorkerSafetyError,
    check_due_gate,
    main,
    run_due_targets,
)


OWNER = "00000000-0000-4000-8000-000000000001"
AMMAN = ZoneInfo("Asia/Amman")
WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ht-studio-automation.yml"


def make_approved_facebook_repo(*, run_time: datetime):
    repo = InMemoryStudioRepository()
    create_time = run_time - timedelta(hours=5)
    scheduled = run_time.replace(hour=11, minute=30, second=0, microsecond=0)
    payload = StudioPostPayload.model_validate({
        "master_text": "Approved manual dry-run post",
        "target_platforms": ["facebook"],
        "scheduled_for": scheduled.isoformat(),
        "variants": {
            "facebook": {
                "message": "Approved Facebook text",
                "post_type": "text",
                "link_url": None,
                "first_comment": None,
            }
        },
    })
    report = PreflightReport(
        overall_status="ready_for_dry_run",
        simulation_status="ready",
        idempotency_key="a" * 64,
        results=[],
    )
    repo._now = lambda: create_time.astimezone(timezone.utc)
    repo.save_draft(OWNER, {
        "id": "draft-wave3d-manual-001",
        "title": "Manual dry-run",
        "payload": payload.model_dump(mode="json"),
    })
    approval = repo.create_approval(
        OWNER,
        "draft-wave3d-manual-001",
        payload,
        report,
        create_time,
    )
    repo.decide_approval(OWNER, approval["id"], "approved", create_time)
    repo.save_schedule({
        "p_owner_user_id": OWNER,
        "p_target_key": "facebook_news_publish",
        "p_enabled": True,
        "p_execution_mode": "dry_run",
        "p_require_approval": True,
        "p_timezone": "Asia/Amman",
        "p_schedule_slots": [{
            "local_time": "11:30",
            "weekdays": [scheduled.weekday()],
        }],
    })
    repo._now = lambda: run_time.astimezone(timezone.utc)
    return repo, approval, scheduled


def handler_factory(_repository, _owner_id, due_targets):
    def dry_run_handler(_job):
        return {"status": "dry_run_completed", "external_request_count": 0}
    return {
        target: dry_run_handler
        for target in due_targets
    }


class WorkflowYamlTests(unittest.TestCase):
    def test_workflow_has_exact_schedule_dispatch_modes_and_secret_allowlist(self):
        self.assertTrue(WORKFLOW_PATH.is_file())
        source = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^\s*(push|pull_request):")
        self.assertNotRegex(source, r"(?i)PERSONAL_ACCESS_TOKEN|GH_TOKEN|GITHUB_TOKEN")
        self.assertNotRegex(source, r"(?i)AGNES|PIXABAY|PEXELS|YOUTUBE")
        self.assertNotIn("validate.yml", source)

        secret_refs = set(re.findall(r"\$\{\{\s*secrets\.([A-Z0-9_]+)\s*\}\}", source))
        variable_refs = set(re.findall(r"\$\{\{\s*vars\.([A-Z0-9_]+)\s*\}\}", source))
        self.assertEqual(secret_refs, {
            "SUPABASE_URL",
            "SUPABASE_SERVICE_ROLE_KEY",
            "TOKEN_ENCRYPTION_KEY",
            "GEMINI_API_KEY",
        })
        self.assertEqual(variable_refs, {"HT_STUDIO_ALLOWED_USER_IDS"})

        expected_crons = [
            "0 21 * * *", "0 4 * * *", "0 6 * * *", "0 12 * * *",
            "0 13 * * *", "0 16 * * *", "0 17 * * *", "0 18 * * *",
        ]
        if yaml is None:
            self.assertIn("workflow_dispatch:", source)
            self.assertIn("options:\n          - dry_run\n          - live", source)
            self.assertIn("default: dry_run", source)
            self.assertIn("timeout-minutes: 20", source)
            self.assertIn("cancel-in-progress: false", source)
            self.assertIn("contents: read", source)
            self.assertIn("needs_run == 'true' && steps.gate.outputs.needs_ffmpeg == 'true'", source)
            for cron in expected_crons:
                self.assertIn(f'cron: "{cron}"', source)
            self.assertIn("python -m workers.runner", source)
            return

        workflow = yaml.load(source, Loader=yaml.BaseLoader)
        self.assertEqual(set(workflow["on"]), {"schedule", "workflow_dispatch"})
        self.assertEqual([item["cron"] for item in workflow["on"]["schedule"]], expected_crons)
        inputs = workflow["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["mode"]["type"], "choice")
        self.assertEqual(inputs["mode"]["options"], ["dry_run", "live"])
        self.assertEqual(inputs["mode"]["default"], "dry_run")
        self.assertEqual(inputs["target_key"]["options"], [
            "all_due",
            "facebook_news_generate",
            "facebook_news_publish",
            "instagram_reels_generate",
            "instagram_reels_publish",
        ])
        self.assertEqual(inputs["allow_manual_window_override"]["type"], "boolean")
        self.assertEqual(inputs["allow_manual_window_override"]["default"], "false")
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(workflow["concurrency"]["cancel-in-progress"], "false")
        self.assertEqual(workflow["jobs"]["automation"]["timeout-minutes"], "20")

        job = workflow["jobs"]["automation"]
        self.assertEqual(job["env"]["SUPABASE_URL"], "${{ secrets.SUPABASE_URL }}")
        setup = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/setup-python"))
        self.assertEqual(setup["with"]["python-version"], "3.11")
        self.assertEqual(setup["with"]["cache"], "pip")
        gate = next(step for step in job["steps"] if step.get("id") == "gate")
        self.assertIn("--check-gate", gate["run"])
        self.assertIn('MODE="scheduled"', gate["run"])
        ffmpeg = next(step for step in job["steps"] if "FFmpeg" in step.get("name", ""))
        self.assertIn("needs_run == 'true'", ffmpeg["if"])
        self.assertIn("needs_ffmpeg == 'true'", ffmpeg["if"])
        run = next(step for step in job["steps"] if step.get("name") == "Run owner-scoped jobs")
        self.assertIn("--run", run["run"])
        self.assertIn("--mode", run["run"])


class RunnerCliTests(unittest.TestCase):
    def test_check_gate_is_read_only_and_target_scoped(self):
        now = datetime(2026, 12, 19, 11, 30, tzinfo=AMMAN)
        repo, _approval, _scheduled = make_approved_facebook_repo(run_time=now)
        output = io.StringIO()
        with patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER}, clear=False):
            with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
                with contextlib.redirect_stdout(output):
                    code = main(
                        ["--check-gate", "--mode", "dry_run", "--target-key", "facebook_news_publish"],
                        repository_factory=lambda: repo,
                        now=now,
                    )
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(result["needs_run"])
        self.assertEqual(result["due_targets"], ["facebook_news_publish"])
        self.assertEqual(repo._jobs[0]["status"], "queued")

    def test_run_executes_only_due_owner_scoped_dry_run_job(self):
        now = datetime(2026, 12, 19, 11, 30, tzinfo=AMMAN)
        repo, approval, _scheduled = make_approved_facebook_repo(run_time=now)
        output = io.StringIO()
        with patch.dict(os.environ, {"HT_STUDIO_ALLOWED_USER_IDS": OWNER}, clear=False):
            with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
                with contextlib.redirect_stdout(output):
                    code = main(
                        ["--run", "--mode", "dry_run", "--target-key", "facebook_news_publish"],
                        repository_factory=lambda: repo,
                        handlers_factory=handler_factory,
                        now=now,
                    )
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(repo._jobs[0]["status"], "dry_run_completed")
        self.assertEqual(repo.get_approval(OWNER, approval["id"])["status"], "dry_run_completed")

    def test_manual_window_override_runs_only_existing_approved_publish_job(self):
        now = datetime(2026, 12, 19, 14, 0, tzinfo=AMMAN)
        repo, approval, _scheduled = make_approved_facebook_repo(run_time=now)
        output = io.StringIO()
        with patch.dict(os.environ, {
            "HT_STUDIO_ALLOWED_USER_IDS": OWNER,
            "GITHUB_EVENT_NAME": "workflow_dispatch",
        }, clear=False):
            with patch.object(
                repo, "enqueue_scheduled_job",
                side_effect=AssertionError("manual override must not enqueue or create jobs"),
            ):
                with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
                    with contextlib.redirect_stdout(output):
                        code = main(
                            [
                                "--run", "--mode", "dry_run",
                                "--target-key", "facebook_news_publish",
                                "--allow-manual-window-override",
                            ],
                            repository_factory=lambda: repo,
                            handlers_factory=handler_factory,
                            now=now,
                        )
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(repo._jobs), 1)
        self.assertEqual(repo._jobs[0]["status"], "dry_run_completed")
        self.assertEqual(repo.get_approval(OWNER, approval["id"])["status"], "dry_run_completed")

    def test_manual_override_requires_workflow_dispatch_event(self):
        output = io.StringIO()
        with patch.dict(os.environ, {
            "HT_STUDIO_ALLOWED_USER_IDS": OWNER,
            "GITHUB_EVENT_NAME": "local_shell",
        }, clear=False):
            with contextlib.redirect_stdout(output):
                code = main(
                    ["--check-gate", "--allow-manual-window-override"],
                    repository_factory=lambda: self.fail("override must fail before repository access"),
                )
        self.assertEqual(code, 2)
        self.assertIn("manual_override_workflow_dispatch_only", output.getvalue())

    def test_manual_override_rejects_generation_and_never_runs_without_approval(self):
        now = datetime(2026, 12, 19, 14, 0, tzinfo=AMMAN)
        repo, _approval, _scheduled = make_approved_facebook_repo(run_time=now)
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}, clear=False):
            with self.assertRaisesRegex(WorkerSafetyError, "manual_override_publish_only"):
                check_due_gate(
                    repo,
                    OWNER,
                    target_key="facebook_news_generate",
                    allow_manual_window_override=True,
                    allowed_owner_ids=(OWNER,),
                    now=now,
                )

        empty_repo = InMemoryStudioRepository()
        empty_repo._now = lambda: now.astimezone(timezone.utc)
        empty_repo.save_schedule({
            "p_owner_user_id": OWNER,
            "p_target_key": "facebook_news_publish",
            "p_enabled": True,
            "p_execution_mode": "dry_run",
            "p_require_approval": True,
            "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{
                "local_time": "11:30",
                "weekdays": [now.weekday()],
            }],
        })
        with patch.dict(os.environ, {
            "HT_STUDIO_ALLOWED_USER_IDS": OWNER,
            "GITHUB_EVENT_NAME": "workflow_dispatch",
        }, clear=False):
            gate = check_due_gate(
                empty_repo,
                OWNER,
                target_key="facebook_news_publish",
                allow_manual_window_override=True,
                allowed_owner_ids=(OWNER,),
                now=now,
            )
            result = run_due_targets(
                empty_repo,
                OWNER,
                {"facebook_news_publish": lambda _job: {"status": "dry_run_completed"}},
                target_key="facebook_news_publish",
                allow_manual_window_override=True,
                allowed_owner_ids=(OWNER,),
                now=now,
                gate=gate,
            )
        self.assertTrue(gate["needs_run"])
        self.assertEqual(result, [{"status": "no_op", "reason": "no_approved_publish_jobs"}])
        self.assertEqual(empty_repo._jobs, [])

    def test_manual_override_all_due_excludes_generation_targets(self):
        now = datetime(2026, 12, 19, 14, 0, tzinfo=AMMAN)
        repo, _approval, _scheduled = make_approved_facebook_repo(run_time=now)
        repo.save_schedule({
            "p_owner_user_id": OWNER,
            "p_target_key": "facebook_news_generate",
            "p_enabled": True,
            "p_execution_mode": "dry_run",
            "p_require_approval": True,
            "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{
                "local_time": "11:30",
                "weekdays": [now.weekday()],
            }],
        })
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}, clear=False):
            gate = check_due_gate(
                repo,
                OWNER,
                target_key="all_due",
                allow_manual_window_override=True,
                allowed_owner_ids=(OWNER,),
                now=now,
            )
        self.assertEqual(gate["due_targets"], ["facebook_news_publish"])

    def test_ffmpeg_gate_is_only_required_for_due_instagram_generation(self):
        now = datetime(2026, 12, 19, 11, 30, tzinfo=AMMAN)
        repo = InMemoryStudioRepository()
        repo.save_schedule({
            "p_owner_user_id": OWNER,
            "p_target_key": "instagram_reels_generate",
            "p_enabled": True,
            "p_execution_mode": "dry_run",
            "p_require_approval": True,
            "p_timezone": "Asia/Amman",
            "p_schedule_slots": [{
                "local_time": "11:30",
                "weekdays": [now.weekday()],
            }],
        })
        gate = check_due_gate(
            repo,
            OWNER,
            target_key="instagram_reels_generate",
            allowed_owner_ids=(OWNER,),
            now=now,
            ffmpeg_available=False,
            ffprobe_available=False,
        )
        self.assertTrue(gate["needs_run"])
        self.assertTrue(gate["needs_ffmpeg"])


if __name__ == "__main__":
    unittest.main()
