from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from herdr_ai_memory.app import launch_popup, run_picker
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import PluginConfig, ProjectScope, Selection, Workstream
from herdr_ai_memory.registry import LaunchRecord


class FakeRepository:
    def __init__(self, database_path):
        """Accept same construction boundary as real repository."""

        self.database_path = database_path

    def list_for(self, scope):
        """Return one checkout-local workstream."""

        return [Workstream("feature", "codex", 1, False)]

    def name_exists(self, scope, name):
        """Model duplicate check for existing fixture."""

        return name == "feature"


class FakeSelector:
    selection = Selection("cancel")

    def choose(self, workstreams, duplicate_check):
        """Return scenario-controlled selection."""

        return self.selection


class TerminateThenCancelSelector:
    calls = 0

    def choose(self, workstreams, duplicate_check):
        """Terminate once, then prove refreshed picker iteration."""
        self.__class__.calls += 1
        return Selection("terminate", "feature") if self.calls == 1 else Selection("cancel")


class TerminateAndCloseSelector:
    def choose(self, workstreams, duplicate_check):
        """Request graceful termination followed by workspace close."""
        return Selection("terminate_and_close", "feature")


class CloseThenCancelSelector:
    calls = 0

    def choose(self, workstreams, duplicate_check):
        """Request close once, then leave refreshed picker."""
        self.__class__.calls += 1
        if self.calls == 1:
            return Selection("terminate_and_close", "feature")
        return Selection("cancel")


class RestartThenCancelSelector:
    calls = 0

    def choose(self, workstreams, duplicate_check):
        """Request Fresh restart once, then leave after a failed termination."""
        self.__class__.calls += 1
        if self.calls == 1:
            return Selection("restart_fresh", "feature", True)
        return Selection("cancel")


class RecordingWorkspaceClient:
    closed = []
    runs = []

    def __init__(self, executable):
        """Accept Herdr executable and reset through class fixture."""
        self.executable = executable

    def close_workspace(self, workspace_id):
        """Record exact workspace close target."""
        self.closed.append(workspace_id)

    def run(self, pane_id, command):
        """Record command submitted to an existing verified agent pane."""
        self.runs.append((pane_id, command))


class FailingWorkspaceClient(RecordingWorkspaceClient):
    def close_workspace(self, workspace_id):
        """Record close attempt and simulate Herdr refusal."""
        self.closed.append(workspace_id)
        raise PluginError(f"workspace {workspace_id}: expected closable workspace")


class FakeLayout:
    calls = []

    def __init__(self, client):
        """Accept same client injection as real layout."""

        self.client = client

    def apply(self, pane, tab, cwd, command, after_agent_start=lambda pane_id: None):
        """Record observable layout launch request."""

        self.calls.append((pane, tab, cwd, command))
        after_agent_start("workspace-1:agent")
        return "workspace-1:agent"


class AppFlowTests(unittest.TestCase):
    def picker_environment(self, directory):
        return {
            "HERDR_AI_MEMORY_AGENT": "codex",
            "HERDR_AI_MEMORY_SOURCE_PANE": "pane-1",
            "HERDR_AI_MEMORY_SOURCE_TAB": "tab-1",
            "HERDR_AI_MEMORY_SOURCE_WORKSPACE": "workspace-1",
            "HERDR_AI_MEMORY_SOURCE_CWD": directory,
            "HERDR_PLUGIN_CONFIG_DIR": directory,
            "HERDR_BIN_PATH": "fake-herdr",
        }

    def run_selection(self, selection):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            FakeSelector.selection = selection
            FakeLayout.calls = []
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=FakeSelector,
                LayoutBuilder=FakeLayout,
            ):
                status = run_picker(self.picker_environment(directory))
            return status, list(FakeLayout.calls)

    def test_popup_launcher_opens_without_targeting_active_pane(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {"HERDR_ENV": "1", "HERDR_PANE_ID": "p1", "HERDR_TAB_ID": "t1", "HERDR_WORKSPACE_ID": "w1"}
            completed = subprocess.CompletedProcess([], 0, directory + "\n", "")
            opened = subprocess.CompletedProcess([], 0, "", "")
            with patch("herdr_ai_memory.app.Path.cwd", return_value=Path(directory)), \
                 patch("herdr_ai_memory.app.shutil.which", return_value="herdr"), \
                 patch("herdr_ai_memory.app.subprocess.run", side_effect=[completed, opened]) as runner:
                self.assertEqual(launch_popup(["--agent", "codex"], environment), 0)
            command = runner.call_args_list[1].args[0]
            self.assertNotIn("--target-pane", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_PANE=p1", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_CWD=" + directory, command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_WORKSPACE=w1", command)
            self.assertNotIn("--placement", command)

    def test_create_and_resume_build_only_supported_commands(self):
        status, create_calls = self.run_selection(Selection("new", "fresh"))
        self.assertEqual(status, 0)
        self.assertIn("--new fresh codex", create_calls[0][3])
        status, resume_calls = self.run_selection(Selection("resume", "feature"))
        self.assertEqual(status, 0)
        self.assertIn("--workstream feature codex", resume_calls[0][3])

    def test_fresh_selection_reaches_agent_launch_command(self):
        status, calls = self.run_selection(Selection("resume", "feature", True))
        self.assertEqual(status, 0)
        self.assertIn("--workstream feature --fresh codex", calls[0][3])

    def test_fresh_restart_terminates_before_launching_new_session(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            FakeSelector.selection = Selection("restart_fresh", "feature", True)
            FakeLayout.calls = []
            RecordingWorkspaceClient.runs = []
            record = LaunchRecord("feature", "codex", "workspace-1",
                                  "workspace-1:agent", directory)
            terminate = Mock(return_value=record)
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=FakeSelector,
                _terminate_selection=terminate, HerdrClient=RecordingWorkspaceClient,
                LayoutBuilder=FakeLayout,
            ):
                status = run_picker(self.picker_environment(directory))
            terminate.assert_called_once()
            self.assertEqual((status, FakeLayout.calls), (0, []))
            self.assertEqual(RecordingWorkspaceClient.runs[0][0], "workspace-1:agent")
            self.assertIn("--workstream feature --fresh codex", RecordingWorkspaceClient.runs[0][1])

    def test_fresh_restart_failure_never_launches_duplicate_session(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            RestartThenCancelSelector.calls = 0
            FakeLayout.calls = []
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=RestartThenCancelSelector,
                _terminate_selection=Mock(side_effect=PluginError("unsafe target")),
                LayoutBuilder=FakeLayout,
            ), patch("builtins.input", return_value=""):
                status = run_picker(self.picker_environment(directory))
            self.assertEqual((status, FakeLayout.calls), (0, []))

    def test_cancel_does_not_modify_layout(self):
        """Cancellation exits successfully with no pane mutation."""
        status, calls = self.run_selection(Selection("cancel"))
        self.assertEqual((status, calls), (0, []))

    def test_successful_termination_refreshes_picker_without_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            TerminateThenCancelSelector.calls = 0
            environment = self.picker_environment(directory)
            terminate = Mock()
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=TerminateThenCancelSelector,
                _terminate_selection=terminate, LayoutBuilder=FakeLayout,
            ):
                status = run_picker(environment)
            self.assertEqual((status, TerminateThenCancelSelector.calls), (0, 2))
            terminate.assert_called_once()

    def test_e_closes_workspace_only_after_successful_termination(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            RecordingWorkspaceClient.closed = []
            terminate = Mock()
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=TerminateAndCloseSelector,
                _terminate_selection=terminate, HerdrClient=RecordingWorkspaceClient,
            ):
                status = run_picker(self.picker_environment(directory))
            self.assertEqual((status, RecordingWorkspaceClient.closed), (0, ["workspace-1"]))
            terminate.assert_called_once()

    def test_e_keeps_workspace_open_when_termination_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            CloseThenCancelSelector.calls = 0
            RecordingWorkspaceClient.closed = []
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=CloseThenCancelSelector,
                _terminate_selection=Mock(side_effect=PluginError("unsafe target")),
                HerdrClient=RecordingWorkspaceClient,
            ), patch("builtins.input", return_value=""):
                status = run_picker(self.picker_environment(directory))
            self.assertEqual((status, RecordingWorkspaceClient.closed), (0, []))

    def test_e_returns_to_picker_when_workspace_close_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            CloseThenCancelSelector.calls = 0
            FailingWorkspaceClient.closed = []
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=CloseThenCancelSelector,
                _terminate_selection=Mock(), HerdrClient=FailingWorkspaceClient,
            ), patch("builtins.input", return_value=""):
                status = run_picker(self.picker_environment(directory))
            self.assertEqual((status, FailingWorkspaceClient.closed), (0, ["workspace-1"]))

    def test_termination_failure_stays_in_popup_and_renders_error(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            TerminateThenCancelSelector.calls = 0
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=TerminateThenCancelSelector,
                _terminate_selection=Mock(side_effect=PluginError("unsafe target")),
                LayoutBuilder=FakeLayout,
            ), patch("builtins.input", return_value=""), patch("builtins.print") as printer:
                status = run_picker(self.picker_environment(directory))
            self.assertEqual(status, 0)
            self.assertTrue(any("unsafe target" in str(call) for call in printer.call_args_list))

    def test_outside_herdr_fails_without_opening_popup(self):
        with patch("herdr_ai_memory.app.subprocess.run") as runner:
            self.assertEqual(launch_popup([], {}), 1)
        runner.assert_not_called()
