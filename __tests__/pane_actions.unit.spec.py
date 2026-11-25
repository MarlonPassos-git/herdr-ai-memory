import os
import json
from dataclasses import replace
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.pane_actions import (
    require_idle_launch, resume_command, resume_in_pane, selectable_workstreams,
)
from herdr_ai_memory.registry import LaunchRecord
from herdr_ai_memory.sessions import HerdrSession


class RecordingRunner:
    """Capture one subprocess boundary and return a canned listing."""

    def __init__(self, stdout="[]", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.calls = []

    def __call__(self, command, **options):
        """Record command and options before returning the canned result."""
        self.calls.append((command, options))
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, self.stderr)


def record(name="feature", workspace="default", project="project"):
    """Build one plugin launch record with explicit AI Memory scope."""
    return LaunchRecord(name, "codex", "w1", "p1", "/repo", workspace, project)


class SelectableWorkstreamsTests(unittest.TestCase):
    def test_uuid_listing_never_sends_the_ambiguous_project_name(self):
        identifier = "00000000-0000-0000-0000-000000000003"
        runner = RecordingRunner('[{"name":"feature"}]')
        selectable_workstreams(replace(record(), ai_memory_project_id=identifier), runner=runner)
        self.assertIn("--project-id=" + identifier, runner.calls[0][0])
        self.assertNotIn("--project", runner.calls[0][0])

    def test_listing_uses_scope_and_recorded_checkout_cwd(self):
        runner = RecordingRunner(json.dumps([{"name": "feature"}, {"name": "other"}]))
        names = selectable_workstreams(record(), runner=runner)
        self.assertEqual(names, frozenset({"feature", "other"}))
        command, options = runner.calls[0]
        self.assertEqual(command, [
            "ai-memory", "workstreams", "--limit", "100", "--json",
            "--workspace", "default", "--project", "project",
        ])
        self.assertEqual(options["cwd"], "/repo")
        self.assertFalse(options["check"])

    def test_listing_omits_unrecorded_scope(self):
        runner = RecordingRunner()
        selectable_workstreams(record(workspace=None, project=None), runner=runner)
        self.assertEqual(runner.calls[0][0],
                         ["ai-memory", "workstreams", "--limit", "100", "--json"])

    def test_failed_listing_fails_closed(self):
        runner = RecordingRunner(returncode=1, stderr="server offline")
        with self.assertRaisesRegex(PluginError, "server offline"):
            selectable_workstreams(record(), runner=runner)

    def test_malformed_payload_fails_closed(self):
        runner = RecordingRunner(stdout="not json")
        with self.assertRaisesRegex(PluginError, "expected JSON array"):
            selectable_workstreams(record(), runner=runner)

    def test_row_without_name_fails_closed(self):
        runner = RecordingRunner(stdout=json.dumps([{"workstream_id": "01a0"}]))
        with self.assertRaisesRegex(PluginError, "expected non-empty name"):
            selectable_workstreams(record(), runner=runner)


class ResumeCommandTests(unittest.TestCase):
    def test_listed_workstream_resumes_with_fresh(self):
        with patch("herdr_ai_memory.pane_actions.selectable_workstreams",
                   return_value=frozenset({"feature"})):
            command, recreated = resume_command(record(), "codex", True)
        self.assertFalse(recreated)
        self.assertIn("--workstream feature --fresh codex", command)

    def test_unlisted_workstream_is_recreated_with_new(self):
        with patch("herdr_ai_memory.pane_actions.selectable_workstreams",
                   return_value=frozenset({"other"})):
            command, recreated = resume_command(record(), "codex", True)
        self.assertTrue(recreated)
        self.assertIn("--new feature codex", command)
        self.assertNotIn("--workstream", command)
        self.assertNotIn("--fresh", command)
        self.assertIn("--workspace default --project project", command)


class ResumeInPaneTests(unittest.TestCase):
    def test_id_listing_refusal_never_falls_back_to_a_launch(self):
        launch = replace(record(), checkout_root=str(Path.cwd()), herdr_session="/tmp/herdr-tests.sock",
                         ai_memory_project_id="00000000-0000-0000-0000-000000000003")
        registry = Mock(session=HerdrSession("test", "/tmp/herdr-tests.sock"),
                        session_id="/tmp/herdr-tests.sock")
        with patch("herdr_ai_memory.pane_actions.selectable_workstreams", side_effect=PluginError("revoked")), \
             patch("herdr_ai_memory.pane_actions.HerdrClient", self.fake_client()):
            with self.assertRaisesRegex(PluginError, "revoked"):
                resume_in_pane(launch, "codex", False, registry, "herdr")
        self.assertEqual(self.runs, [])
        registry.save.assert_not_called()

    def setUp(self):
        self.runs = []
        self.labels = []

    def fake_client(self):
        runs = self.runs
        labels = self.labels

        class Client:
            def __init__(self, executable, session=None):
                self.executable = executable

            def list_panes(self, workspace_id):
                return [{"pane_id": "p1", "cwd": str(Path.cwd())}]

            def process_info(self, pane_id):
                return {"shell_pid": os.getpid(), "foreground_process_group_id": os.getpid(),
                        "foreground_processes": []}

            def run(self, pane_id, command):
                runs.append((pane_id, command))

            def report_workstream(self, pane_id, name):
                labels.append((pane_id, name))

        return Client

    def test_identity_drift_reports_and_relaunches_with_new(self):
        reporter = Mock()
        with patch("herdr_ai_memory.pane_actions.selectable_workstreams",
                   return_value=frozenset()), \
             patch("herdr_ai_memory.pane_actions.HerdrClient", self.fake_client()):
            resume_in_pane(replace(record(), checkout_root=str(Path.cwd()), herdr_session="/tmp/herdr-tests.sock"),
                           "codex", True, Mock(session=HerdrSession("test", "/tmp/herdr-tests.sock"),
                                               session_id="/tmp/herdr-tests.sock"), "herdr", reporter)
        self.assertIn("--new feature codex", self.runs[0][1])
        self.assertIn("recreating with --new", reporter.call_args.args[0])

    def test_unverifiable_listing_keeps_recorded_launch(self):
        reporter = Mock()
        with patch("herdr_ai_memory.pane_actions.selectable_workstreams",
                   side_effect=PluginError("server offline")), \
             patch("herdr_ai_memory.pane_actions.HerdrClient", self.fake_client()):
            resume_in_pane(replace(record(), checkout_root=str(Path.cwd()), herdr_session="/tmp/herdr-tests.sock"),
                           "codex", True, Mock(session=HerdrSession("test", "/tmp/herdr-tests.sock"),
                                               session_id="/tmp/herdr-tests.sock"), "herdr", reporter)
        self.assertIn("--workstream feature --fresh codex", self.runs[0][1])
        self.assertIn("relaunching with --workstream", reporter.call_args.args[0])


class ShellHandoffTests(unittest.TestCase):
    def setUp(self):
        self.checkout = Path.cwd()
        self.record = replace(record(), checkout_root=str(self.checkout),
                              herdr_session="/tmp/herdr-tests.sock")
        self.registry = Mock(session=HerdrSession("test", "/tmp/herdr-tests.sock"),
                             session_id="/tmp/herdr-tests.sock")
        self.client = Mock()
        self.client.list_panes.return_value = [{"pane_id": "p1", "cwd": str(self.checkout)}]
        self.idle = {"shell_pid": os.getpid(), "foreground_process_group_id": os.getpid(),
                     "foreground_processes": [{"pid": os.getpid()}]}
        self.preparing_prompt = {**self.idle, "foreground_processes": [{"pid": os.getpid() + 1}]}
        self.sleeper = Mock()

    def test_certified_handoff_waits_for_prompt_subprocess_to_finish(self):
        self.client.process_info.side_effect = [self.preparing_prompt, self.idle]
        require_idle_launch(self.record, self.registry, self.client,
                             idle_attempts=3, sleeper=self.sleeper)
        self.sleeper.assert_called_once()

    def test_occupied_shell_is_refused_after_bounded_wait(self):
        self.client.process_info.return_value = self.preparing_prompt
        with self.assertRaisesRegex(PluginError, "expected idle shell"):
            require_idle_launch(self.record, self.registry, self.client,
                                 idle_attempts=3, sleeper=self.sleeper)
        self.assertEqual(self.client.process_info.call_count, 3)

    def test_shell_replacement_is_refused_during_wait(self):
        self.client.process_info.side_effect = [self.preparing_prompt, {**self.idle, "shell_pid": 200}]
        with self.assertRaisesRegex(PluginError, "expected unchanged shell"):
            require_idle_launch(self.record, self.registry, self.client,
                                 idle_attempts=3, sleeper=self.sleeper)

    def test_checkout_change_is_refused_during_wait(self):
        self.client.process_info.return_value = self.preparing_prompt
        self.client.list_panes.side_effect = [
            [{"pane_id": "p1", "cwd": str(self.checkout)}],
            [{"pane_id": "p1", "cwd": str(self.checkout.parent)}],
        ]
        with self.assertRaisesRegex(PluginError, "expected checkout"):
            require_idle_launch(self.record, self.registry, self.client,
                                 idle_attempts=3, sleeper=self.sleeper)
