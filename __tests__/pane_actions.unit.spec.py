import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.pane_actions import (
    require_idle_launch,
    resume_in_pane,
)
from herdr_ai_memory.registry import LaunchRecord
from herdr_ai_memory.sessions import HerdrSession


def record(name="feature", workspace="default", project="project"):
    """Build one plugin launch record with explicit AI Memory scope."""
    return LaunchRecord(name, "codex", "w1", "p1", "/repo", workspace, project)


class ResumeInPaneTests(unittest.TestCase):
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

    def test_unscoped_legacy_launch_cannot_create_in_an_inferred_project(self):
        launch = replace(record(workspace=None, project=None), checkout_root=str(Path.cwd()),
                         herdr_session="/tmp/herdr-tests.sock")
        registry = Mock(session=HerdrSession("test", "/tmp/herdr-tests.sock"),
                        session_id="/tmp/herdr-tests.sock")
        with patch("herdr_ai_memory.pane_actions.HerdrClient", self.fake_client()):
            resume_in_pane(launch, "codex", True, registry, "herdr", or_new=True)

        self.assertIn("--workstream feature --fresh codex", self.runs[0][1])
        self.assertNotIn("--or-new", self.runs[0][1])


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

    def test_relaunch_refuses_a_replacement_shell_before_dispatch(self):
        self.client.process_info.side_effect = [self.idle, {**self.idle, "shell_pid": 200}]
        with patch("herdr_ai_memory.pane_actions.HerdrClient", return_value=self.client):
            with self.assertRaisesRegex(PluginError, "expected unchanged shell"):
                resume_in_pane(self.record, "codex", True, self.registry, "herdr")

        self.client.run.assert_not_called()
        self.registry.save.assert_not_called()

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
