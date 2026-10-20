from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from herdr_ai_memory.app import _picker_harnesses, launch_popup, run_picker
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import PluginConfig, ProjectScope, Selection, Workstream, WorktreeTarget
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry


class FakeRepository:
    def __init__(self, database_path):
        """Accept same construction boundary as real repository."""

        self.database_path = database_path

    def list_for(self, scope):
        """Return one checkout-local workstream."""

        return [Workstream("feature", "codex", 1, False)]

    def list_for_roots(self, scope, checkout_roots):
        """Return fixture rows through linked-checkout query boundary."""

        return self.list_for(scope)

    def name_exists(self, scope, name):
        """Model duplicate check for existing fixture."""

        return name == "feature"


class FakeSelector:
    selection = Selection("cancel")
    settings = None

    def __init__(self, **settings):
        """Record picker agent configuration."""
        self.__class__.settings = settings

    def choose(self, workstreams, duplicate_check):
        """Return scenario-controlled selection."""

        return self.selection


class TerminateThenCancelSelector(FakeSelector):
    calls = 0

    def choose(self, workstreams, duplicate_check):
        """Terminate once, then prove refreshed picker iteration."""
        self.__class__.calls += 1
        return Selection("terminate", "feature") if self.calls == 1 else Selection("cancel")


class RestartThenCancelSelector(FakeSelector):
    calls = 0

    def choose(self, workstreams, duplicate_check):
        """Request Fresh restart once, then leave after a failed termination."""
        self.__class__.calls += 1
        if self.calls == 1:
            return Selection("restart_fresh", "feature", True)
        return Selection("cancel")


class RecordingWorkspaceClient:
    runs = []
    checkout = None

    def __init__(self, executable, session=None):
        """Accept Herdr executable and reset through class fixture."""
        self.executable = executable

    def run(self, pane_id, command):
        """Record command submitted to an existing verified agent pane."""
        self.runs.append((pane_id, command))

    def list_panes(self, workspace_id):
        return [{"pane_id": "workspace-1:agent", "cwd": str(self.checkout)}]

    def process_info(self, pane_id):
        return {"shell_pid": 100, "foreground_process_group_id": 100,
                "foreground_processes": [{"pid": 100}]}


class RecordingWorktreeClient:
    created = []
    opened = []
    focused = []
    target = None

    def __init__(self, executable, session=None):
        """Accept same Herdr boundary used by production flow."""
        self.executable = executable

    def create_worktree(self, workspace_id, branch):
        """Record requested source and return scenario target."""
        self.created.append((workspace_id, branch))
        return self.target

    def open_worktree(self, workspace_id, checkout_root):
        """Record reopening an existing linked checkout."""
        self.opened.append((workspace_id, checkout_root))
        return self.target

    def focus_workspace(self, workspace_id):
        """Record focus after successful layout launch."""
        self.focused.append(workspace_id)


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


class FailingWorktreeLayout:
    def __init__(self, client):
        """Accept production layout construction boundary."""
        self.client = client

    def apply(self, pane, tab, cwd, command, after_agent_start=lambda pane_id: None):
        """Model layout failure after worktree creation."""
        raise PluginError(f"worktree layout {cwd}: expected successful launch")


class AppFlowTests(unittest.TestCase):
    def picker_environment(self, directory):
        return {
            "HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock",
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
                resolve_picker_harnesses=Mock(return_value=("codex", "claude")),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=FakeSelector,
                LayoutBuilder=FakeLayout,
            ):
                status = run_picker(self.picker_environment(directory))
            return status, list(FakeLayout.calls)

    def test_popup_launcher_opens_without_targeting_active_pane(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {"HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock", "HERDR_ENV": "1", "HERDR_PANE_ID": "p1", "HERDR_TAB_ID": "t1", "HERDR_WORKSPACE_ID": "w1"}
            opened = subprocess.CompletedProcess([], 0, "", "")
            with patch("herdr_ai_memory.app.Path.cwd", return_value=Path(directory)), \
                 patch("herdr_ai_memory.app.shutil.which", return_value="herdr"), \
                 patch("herdr_ai_memory.app.plugin_config_dir", return_value=Path(directory)), \
                 patch("herdr_ai_memory.app.subprocess.run", return_value=opened) as runner:
                self.assertEqual(launch_popup(["--agent", "codex"], environment), 0)
            command = runner.call_args.args[0]
            self.assertNotIn("--target-pane", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_PANE=p1", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_CWD=" + directory, command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_WORKSPACE=w1", command)
            self.assertNotIn("--placement", command)

    def test_popup_launcher_omits_agent_override_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {"HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock", "HERDR_ENV": "1", "HERDR_PANE_ID": "p1",
                           "HERDR_TAB_ID": "t1", "HERDR_WORKSPACE_ID": "w1"}
            with patch("herdr_ai_memory.app.Path.cwd", return_value=Path(directory)), \
                 patch("herdr_ai_memory.app.shutil.which", return_value="herdr"), \
                 patch("herdr_ai_memory.app.plugin_config_dir", return_value=Path(directory)), \
                 patch("herdr_ai_memory.app.subprocess.run",
                       return_value=subprocess.CompletedProcess([], 0)) as runner:
                self.assertEqual(launch_popup([], environment), 0)
            command = runner.call_args.args[0]
            self.assertFalse(any("HERDR_AI_MEMORY_AGENT=" in value for value in command))

    def test_explicit_unavailable_agent_is_rejected(self):
        config = PluginConfig(Path("/memory.sqlite"))
        with patch("herdr_ai_memory.app.resolve_picker_harnesses", return_value=("codex",)):
            with self.assertRaisesRegex(PluginError, "requested agent 'claude'.*'claude'"):
                _picker_harnesses({"HERDR_AI_MEMORY_AGENT": "claude"}, config)

    def test_create_and_resume_build_only_supported_commands(self):
        status, create_calls = self.run_selection(Selection("new", "fresh", agent="claude"))
        self.assertEqual(status, 0)
        self.assertIn("--new fresh claude", create_calls[0][3])
        status, resume_calls = self.run_selection(Selection("resume", "feature"))
        self.assertEqual(status, 0)
        self.assertIn("--workstream feature codex", resume_calls[0][3])
        self.assertEqual(FakeSelector.settings["agents"], ("codex", "claude"))

    def test_launch_from_subdirectory_keeps_marker_scope_and_records_checkout_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            nested = root / "nested"
            nested.mkdir()
            (nested / ".ai-memory.toml").write_text(
                'workspace = "custom"\nproject = "pinned-project"\n', encoding="utf-8")
            database = root / "memory.sqlite"
            database.touch()
            FakeSelector.selection = Selection("resume", "feature")
            FakeLayout.calls = []
            environment = self.picker_environment(directory)
            environment["HERDR_AI_MEMORY_SOURCE_CWD"] = str(nested)
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_picker_harnesses=Mock(return_value=("codex",)),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=FakeSelector,
                LayoutBuilder=FakeLayout,
            ):
                self.assertEqual(run_picker(environment), 0)
            record = LaunchRegistry(root / "launches.json").find(root, "feature")
            self.assertEqual(FakeLayout.calls[0][2], root)
            self.assertEqual((record.ai_memory_workspace, record.ai_memory_project),
                             ("custom", "pinned-project"))
            self.assertIn("--workspace custom --project pinned-project", FakeLayout.calls[0][3])

    def test_fresh_selection_reaches_agent_launch_command(self):
        status, calls = self.run_selection(Selection("resume", "feature", True))
        self.assertEqual(status, 0)
        self.assertIn("--workstream feature --fresh codex", calls[0][3])

    def test_new_workstream_creates_worktree_launches_there_and_focuses_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "fix-login"
            checkout.mkdir()
            database = root / "memory.sqlite"
            database.touch()
            FakeSelector.selection = Selection(
                "new", "fix-login", agent="codex", worktree_branch="fix/login",
            )
            FakeLayout.calls = []
            RecordingWorktreeClient.created = []
            RecordingWorktreeClient.focused = []
            RecordingWorktreeClient.target = WorktreeTarget(
                "workspace-2", "workspace-2:tab", "workspace-2:root", checkout,
            )
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_picker_harnesses=Mock(return_value=("codex",)),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", root)),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=FakeSelector,
                HerdrClient=RecordingWorktreeClient, LayoutBuilder=FakeLayout,
            ):
                status = run_picker(self.picker_environment(directory))
            record = LaunchRegistry(root / "launches.json").find(checkout, "fix-login")
        self.assertEqual(status, 0)
        self.assertEqual(RecordingWorktreeClient.created, [("workspace-1", "fix/login")])
        self.assertEqual(RecordingWorktreeClient.focused, ["workspace-2"])
        self.assertEqual(FakeLayout.calls[0][:3],
                         ("workspace-2:root", "workspace-2:tab", checkout))
        self.assertIn("--workspace default --project project --new fix-login codex",
                      FakeLayout.calls[0][3])
        self.assertEqual((record.workspace_id, record.ai_memory_project),
                         ("workspace-2", "project"))

    def test_worktree_layout_failure_preserves_workspace_without_focusing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "failed"
            checkout.mkdir()
            database = root / "memory.sqlite"
            database.touch()
            FakeSelector.selection = Selection("new", "failed", worktree_branch="failed")
            RecordingWorktreeClient.created = []
            RecordingWorktreeClient.focused = []
            RecordingWorktreeClient.target = WorktreeTarget("w2", "w2:t1", "w2:p1", checkout)
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_picker_harnesses=Mock(return_value=("codex",)),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", root)),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=FakeSelector,
                HerdrClient=RecordingWorktreeClient, LayoutBuilder=FailingWorktreeLayout,
            ):
                status = run_picker(self.picker_environment(directory))
        self.assertEqual((status, RecordingWorktreeClient.focused), (1, []))
        self.assertEqual(RecordingWorktreeClient.created, [("workspace-1", "failed")])

    def test_inactive_linked_workstream_reopens_original_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            linked = root / "aaa"
            linked.mkdir()
            database = root / "memory.sqlite"
            database.touch()
            FakeSelector.selection = Selection("resume", "aaa", checkout_root=linked)
            FakeLayout.calls = []
            RecordingWorktreeClient.opened = []
            RecordingWorktreeClient.focused = []
            RecordingWorktreeClient.target = WorktreeTarget("w2", "w2:t1", "w2:p1", linked)
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_picker_harnesses=Mock(return_value=("codex",)),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", root)),
                linked_worktree_roots=Mock(return_value=(root, linked)),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=FakeSelector,
                HerdrClient=RecordingWorktreeClient, LayoutBuilder=FakeLayout,
            ):
                status = run_picker(self.picker_environment(directory))
        self.assertEqual((status, RecordingWorktreeClient.opened), (0, [("workspace-1", linked)]))
        self.assertEqual((FakeLayout.calls[0][2], RecordingWorktreeClient.focused), (linked, ["w2"]))

    def test_fresh_restart_terminates_before_launching_new_session(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            FakeSelector.selection = Selection("restart_fresh", "feature", True, "claude")
            FakeLayout.calls = []
            RecordingWorkspaceClient.runs = []
            RecordingWorkspaceClient.checkout = Path(directory)
            record = LaunchRecord("feature", "codex", "workspace-1",
                                  "workspace-1:agent", directory, "eengs-6426", herdr_session="/tmp/herdr-tests.sock")
            terminate = Mock(return_value=record)
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_picker_harnesses=Mock(return_value=("codex", "claude")),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=FakeSelector,
                _terminate_selection=terminate, HerdrClient=RecordingWorkspaceClient,
                LayoutBuilder=FakeLayout,
            ):
                status = run_picker(self.picker_environment(directory))
            terminate.assert_called_once()
            self.assertEqual((status, FakeLayout.calls), (0, []))
            self.assertEqual(RecordingWorkspaceClient.runs[0][0], "workspace-1:agent")
            command = RecordingWorkspaceClient.runs[0][1]
            self.assertIn("--workspace eengs-6426 --workstream feature --fresh claude", command)

    def test_fresh_restart_failure_never_launches_duplicate_session(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            RestartThenCancelSelector.calls = 0
            FakeLayout.calls = []
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_picker_harnesses=Mock(return_value=("codex", "claude")),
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
                resolve_picker_harnesses=Mock(return_value=("codex", "claude")),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=TerminateThenCancelSelector,
                _terminate_selection=terminate, LayoutBuilder=FakeLayout,
            ):
                status = run_picker(environment)
            self.assertEqual((status, TerminateThenCancelSelector.calls), (0, 2))
            terminate.assert_called_once()

    def test_termination_failure_stays_in_popup_and_renders_error(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite"
            database.touch()
            TerminateThenCancelSelector.calls = 0
            with patch.multiple(
                "herdr_ai_memory.app", load_config=Mock(return_value=PluginConfig(database)),
                require_executables=Mock(), require_database=Mock(),
                resolve_picker_harnesses=Mock(return_value=("codex", "claude")),
                resolve_scope=Mock(return_value=ProjectScope("default", "project", Path(directory))),
                WorkstreamRepository=FakeRepository, WorkstreamSelector=TerminateThenCancelSelector,
                _terminate_selection=Mock(side_effect=PluginError("unsafe target")),
                LayoutBuilder=FakeLayout,
            ), patch("builtins.input", return_value=""), patch("builtins.print") as printer:
                status = run_picker(self.picker_environment(directory))
            self.assertEqual(status, 0)
            self.assertTrue(any("unsafe target" in str(call) for call in printer.call_args_list))

    def test_partial_herdr_context_fails_without_opening_popup(self):
        with patch("herdr_ai_memory.app.subprocess.run") as runner:
            self.assertEqual(launch_popup([], {"HERDR_ENV": "1"}), 1)
        runner.assert_not_called()
