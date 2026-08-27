from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from herdr_ai_memory.app import launch_popup, run_picker
from herdr_ai_memory.models import PluginConfig, ProjectScope, Selection, Workstream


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


class FakeLayout:
    calls = []

    def __init__(self, client):
        """Accept same client injection as real layout."""

        self.client = client

    def apply(self, pane, tab, cwd, command):
        """Record observable layout launch request."""

        self.calls.append((pane, tab, cwd, command))


class AppFlowTests(unittest.TestCase):
    def picker_environment(self, directory):
        return {
            "HERDR_AI_MEMORY_AGENT": "codex",
            "HERDR_AI_MEMORY_SOURCE_PANE": "pane-1",
            "HERDR_AI_MEMORY_SOURCE_TAB": "tab-1",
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
            environment = {"HERDR_ENV": "1", "HERDR_PANE_ID": "p1", "HERDR_TAB_ID": "t1"}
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
            self.assertNotIn("--placement", command)

    def test_create_and_resume_build_only_supported_commands(self):
        status, create_calls = self.run_selection(Selection("new", "fresh"))
        self.assertEqual(status, 0)
        self.assertIn("--new fresh codex", create_calls[0][3])
        status, resume_calls = self.run_selection(Selection("resume", "feature"))
        self.assertEqual(status, 0)
        self.assertIn("--workstream feature codex", resume_calls[0][3])

    def test_cancel_does_not_modify_layout(self):
        """Cancellation exits successfully with no pane mutation."""
        status, calls = self.run_selection(Selection("cancel"))
        self.assertEqual((status, calls), (0, []))

    def test_outside_herdr_fails_without_opening_popup(self):
        with patch("herdr_ai_memory.app.subprocess.run") as runner:
            self.assertEqual(launch_popup([], {}), 1)
        runner.assert_not_called()
