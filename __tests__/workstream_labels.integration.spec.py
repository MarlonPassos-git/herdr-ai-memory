from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from herdr_ai_memory.app import _launch_at_target
from herdr_ai_memory.commands import HerdrClient, METADATA_SOURCE, WORKSTREAM_TOKEN
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import Selection
from herdr_ai_memory.registry import LaunchRegistry
from herdr_ai_memory.scope import ProjectScope
from herdr_ai_memory.sessions import HerdrSession


class PaneExecutor:
    def __init__(self):
        self.tokens = {"agent-pane": {"other_plugin": "keep"}}
        self.calls = []
        self.fail_metadata = False
        self.fail_agent = False

    def __call__(self, argv, **options):
        self.calls.append((argv, options))
        command = argv[1:]
        if command[:2] == ["pane", "split"]:
            direction = command[command.index("--direction") + 1]
            pane = "agent-pane" if direction == "right" else "shell-pane"
            result = {"pane": {"pane_id": pane}}
        elif command[:2] == ["pane", "run"]:
            if self.fail_agent and command[2] == "agent-pane":
                return subprocess.CompletedProcess(argv, 1, "", "submission failed")
            result = {}
        elif command[:2] == ["pane", "report-metadata"]:
            if self.fail_metadata:
                return subprocess.CompletedProcess(argv, 1, "", "metadata unavailable")
            tokens = self.tokens.setdefault(command[2], {})
            if "--token" in command:
                key, value = command[command.index("--token") + 1].split("=", 1)
                tokens[key] = value
            else:
                tokens.pop(command[command.index("--clear-token") + 1], None)
            return subprocess.CompletedProcess(argv, 0, "", "")
        elif command[:2] == ["tab", "rename"]:
            result = {}
        else:
            raise AssertionError(f"Unexpected command: {command!r}")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"result": result}), "")


class WorkstreamLabelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.checkout = Path(temporary.name)
        self.session = HerdrSession("test", "/tmp/labels/herdr.sock")
        self.executor = PaneExecutor()
        self.client = HerdrClient("herdr", self.executor, self.session, environment={})
        self.registry = LaunchRegistry(self.checkout / "launches.json", self.session)

    def launch(self):
        _launch_at_target(
            Selection("new", "my-workstream"), self.registry, "editor-pane", "t1", "w1",
            self.checkout, ProjectScope("team", "project", self.checkout), "codex", self.client, None,
        )

    def test_new_workstream_labels_only_its_agent_pane_after_launch(self):
        self.launch()
        self.assertEqual(self.executor.tokens, {"agent-pane": {
            "other_plugin": "keep", WORKSTREAM_TOKEN: "my-workstream",
        }})
        record = self.registry.find(self.checkout, "my-workstream")
        self.assertEqual(record.pane_id, "agent-pane")
        reports = [(argv, options) for argv, options in self.executor.calls
                   if argv[1:3] == ["pane", "report-metadata"]]
        self.assertEqual(reports[0][0], [
            "herdr", "pane", "report-metadata", "agent-pane", "--source", METADATA_SOURCE,
            "--token", f"{WORKSTREAM_TOKEN}=my-workstream",
        ])
        self.assertEqual(reports[0][1]["env"]["HERDR_SOCKET_PATH"], self.session.socket_path)

    def test_replacement_and_clear_preserve_other_plugin_tokens(self):
        self.client.report_workstream("agent-pane", "first")
        self.client.report_workstream("agent-pane", "next")
        self.assertEqual(self.executor.tokens["agent-pane"][WORKSTREAM_TOKEN], "next")
        self.client.report_workstream("agent-pane", None)
        self.assertEqual(self.executor.tokens["agent-pane"], {"other_plugin": "keep"})

    def test_metadata_failure_keeps_successful_launch_and_registry(self):
        self.executor.fail_metadata = True
        warning = StringIO()
        with redirect_stderr(warning):
            self.launch()
        self.assertIsNotNone(self.registry.find(self.checkout, "my-workstream"))
        self.assertIn("could not update workstream label", warning.getvalue())
        self.assertIn("metadata unavailable", warning.getvalue())
        self.assertTrue(any(argv[1:4] == ["pane", "run", "editor-pane"]
                            for argv, _ in self.executor.calls))

    def test_failed_agent_submission_does_not_publish_or_record_workstream(self):
        self.executor.fail_agent = True
        with self.assertRaisesRegex(PluginError, "submission failed"):
            self.launch()
        self.assertEqual(self.registry.all(), [])
        self.assertNotIn(WORKSTREAM_TOKEN, self.executor.tokens["agent-pane"])

    def test_successful_metadata_command_can_be_silent(self):
        warning = StringIO()
        with redirect_stderr(warning):
            self.assertTrue(self.client.report_workstream("agent-pane", "feature"))
        self.assertEqual(warning.getvalue(), "")
