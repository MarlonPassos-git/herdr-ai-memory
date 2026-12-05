import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.close_workspace import close_active_workspace
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import PluginConfig, ProjectScope, Workstream
from herdr_ai_memory.registry import LaunchRecord


class FakeRegistry:
    records = []

    def __init__(self, path, session=None):
        self.path = path
        self.session = session

    def for_workspace(self, workspace_id):
        return [record for record in self.records if record.workspace_id == workspace_id]


class FakeRepository:
    rows = []

    def __init__(self, database_path):
        self.database_path = database_path

    def list_for(self, scope):
        return self.rows


class RecordingHerdr:
    closed = []
    events = []

    def __init__(self, executable, session=None):
        self.executable = executable

    def close_workspace(self, workspace_id):
        self.closed.append(workspace_id)
        self.events.append(f"closed:{workspace_id}")


class CloseWorkspaceCommandTests(unittest.TestCase):
    def environment(self, directory):
        return {"HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock", "HERDR_ACTIVE_WORKSPACE_ID": "w1", "HERDR_ACTIVE_PANE_CWD": directory,
                "HERDR_ACTIVE_PANE_ID": "focused-editor", "HERDR_BIN_PATH": "herdr",
                "XDG_STATE_HOME": directory}

    def run_close(self, directory, terminate):
        database = Path(directory) / "memory.sqlite"
        database.touch()
        with patch.multiple(
            "herdr_ai_memory.close_workspace",
            plugin_config_dir=Mock(return_value=Path(directory)),
            load_config=Mock(return_value=PluginConfig(database)),
            resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
            LaunchRegistry=FakeRegistry, WorkstreamRepository=FakeRepository,
            HerdrClient=RecordingHerdr, RunTerminator=Mock(return_value=Mock(terminate=terminate)),
        ):
            return close_active_workspace(self.environment(directory))

    def test_managed_workspace_terminates_before_close(self):
        with tempfile.TemporaryDirectory() as directory:
            FakeRegistry.records = [LaunchRecord("feature", "codex", "w1", "p1", directory, herdr_session="/tmp/herdr-tests.sock")]
            FakeRepository.rows = [Workstream("feature", "codex", 1, True, Mock())]
            RecordingHerdr.closed = []
            RecordingHerdr.events = []
            terminate = Mock(side_effect=lambda *args: RecordingHerdr.events.append("terminated"))
            status = self.run_close(directory, terminate)
            self.assertEqual((status, RecordingHerdr.events), (0, ["terminated", "closed:w1"]))

    def test_unmanaged_workspace_uses_normal_close(self):
        with tempfile.TemporaryDirectory() as directory:
            FakeRegistry.records = []
            FakeRepository.rows = []
            RecordingHerdr.closed = []
            terminate = Mock()
            status = self.run_close(directory, terminate)
            self.assertEqual((status, RecordingHerdr.closed), (0, ["w1"]))
            terminate.assert_not_called()

    def test_subdirectory_launch_closes_using_its_recorded_memory_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            FakeRegistry.records = [LaunchRecord(
                "feature", "codex", "w1", "p1", directory, "custom", "pinned-project",
                herdr_session="/tmp/herdr-tests.sock")]
            workstream = Workstream("feature", "codex", 1, True, Mock(), "custom")
            expected_scope = ProjectScope("custom", "pinned-project", Path(directory))
            RecordingHerdr.closed = []
            terminate = Mock()
            with patch.object(FakeRepository, "list_for", autospec=True,
                              side_effect=lambda repository, scope: [workstream] if scope == expected_scope else []):
                status = self.run_close(directory, terminate)
            self.assertEqual((status, RecordingHerdr.closed), (0, ["w1"]))
            self.assertEqual(terminate.call_args.args[0], workstream)

    def test_termination_failure_keeps_workspace_open(self):
        with tempfile.TemporaryDirectory() as directory:
            FakeRegistry.records = [LaunchRecord("feature", "codex", "w1", "p1", directory, herdr_session="/tmp/herdr-tests.sock")]
            FakeRepository.rows = [Workstream("feature", "codex", 1, True, Mock())]
            RecordingHerdr.closed = []
            error = PluginError("unsafe target: fixture-secret", code="wrapper_arguments_mismatch")
            status = self.run_close(directory, Mock(side_effect=error))
            self.assertEqual((status, RecordingHerdr.closed), (1, []))
            raw_event = (Path(directory) / "herdr-ai-memory/events.jsonl").read_text()
            event = json.loads(raw_event)
            self.assertEqual((event["action"], event["code"]), ("close_workspace", "wrapper_arguments_mismatch"))
            self.assertEqual((event["workspace_id"], event["pane_id"], event["workstream"]), ("w1", "p1", "feature"))
            self.assertNotIn("fixture-secret", raw_event)
