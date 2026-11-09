from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import tempfile
import unittest

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.switch_agent import confirm_switch_agent


class RecordingHerdrClient:
    runs = []
    labels = []
    checkout = None

    def __init__(self, executable, session=None):
        self.executable = executable

    def run(self, pane_id, command):
        self.runs.append((pane_id, command))

    def report_workstream(self, pane_id, name):
        self.labels.append((pane_id, name))

    def list_panes(self, workspace_id):
        return [{"pane_id": pane, "cwd": str(self.checkout)} for pane in ("p1", "agent-pane")]

    def process_info(self, pane_id):
        return {"shell_pid": 100, "foreground_process_group_id": 100,
                "foreground_processes": [{"pid": 100}]}


class SwitchAgentFlowTests(unittest.TestCase):
    def setUp(self):
        RecordingHerdrClient.runs = []
        RecordingHerdrClient.labels = []

    def environment(self, config_dir: str, checkout: Path) -> dict[str, str]:
        return {
            "HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock",
            "HERDR_PLUGIN_CONFIG_DIR": config_dir, "HERDR_BIN_PATH": "herdr-test",
            "HERDR_AI_MEMORY_SOURCE_WORKSPACE": "w1", "HERDR_AI_MEMORY_SOURCE_TAB": "t1",
            "HERDR_AI_MEMORY_SOURCE_PANE": "p1",
            "HERDR_AI_MEMORY_SOURCE_CWD": str(checkout),
        }

    def fixtures(self, root: Path):
        RecordingHerdrClient.checkout = root
        config_dir = root / "config"
        config_dir.mkdir()
        (root / "memory.sqlite").touch()
        (config_dir / "config.toml").write_text(f'database_path = "{root / "memory.sqlite"}"\n')
        record = LaunchRecord("feature", "codex", "w1", "p1", str(root), herdr_session="/tmp/herdr-tests.sock")
        LaunchRegistry(config_dir / "launches.json").save(record)
        return config_dir, record

    def flow_patches(self, active_runs, terminator, agents=("codex", "claude")):
        repository = Mock(return_value=Mock(active_for_checkout=Mock(return_value=active_runs)))
        return ExitStack(), (
            patch("herdr_ai_memory.switch_agent.WorkstreamRepository", repository),
            patch("herdr_ai_memory.switch_agent.resolve_picker_harnesses",
                  Mock(return_value=agents)),
            patch("herdr_ai_memory.pane_actions.RunTerminator", return_value=terminator),
            patch("herdr_ai_memory.pane_actions.HerdrClient", RecordingHerdrClient),
            patch("herdr_ai_memory.pane_actions.ProcfsInspector"),
            patch("herdr_ai_memory.pane_actions.AiMemoryRunClient"),
            patch("herdr_ai_memory.pane_actions.selectable_workstreams",
                  Mock(return_value=frozenset({"feature"}))),
        )

    def test_current_agent_cancels_without_termination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, _ = self.fixtures(root)
            terminator = Mock()
            stack, patches = self.flow_patches([], terminator)
            with stack, patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                status = confirm_switch_agent(
                    self.environment(str(config_dir), root),
                    lambda agents, current: ("codex", False),
                )
            self.assertEqual(status, 0)
            terminator.terminate.assert_not_called()
            self.assertEqual(RecordingHerdrClient.runs, [])

    def test_switch_with_active_run_terminates_then_launches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, record = self.fixtures(root)
            active = SimpleNamespace(latest_agent="codex", name="feature", workspace_name="default")
            terminator = Mock()
            terminator.terminate.return_value = record
            stack, patches = self.flow_patches([active], terminator)
            prompts = []
            with stack, patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                status = confirm_switch_agent(
                    self.environment(str(config_dir), root),
                    lambda agents, current: ("claude", False),
                    lambda prompt: prompts.append(prompt) or "y",
                )
            self.assertEqual(status, 0)
            terminator.terminate.assert_called_once()
            self.assertEqual(RecordingHerdrClient.runs[0][0], "p1")
            command = RecordingHerdrClient.runs[0][1]
            self.assertIn("--workstream feature claude", command)
            self.assertNotIn("--fresh", command)
            self.assertIn("Codex", prompts[0])
            saved = LaunchRegistry(config_dir / "launches.json").find(root, "feature")
            self.assertEqual(saved.agent, "claude")

    def test_switch_without_active_run_launches_directly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, _ = self.fixtures(root)
            terminator = Mock()
            stack, patches = self.flow_patches([], terminator)
            reader = Mock()
            with stack, patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                status = confirm_switch_agent(
                    self.environment(str(config_dir), root),
                    lambda agents, current: ("claude", True),
                    reader,
                )
            self.assertEqual(status, 0)
            terminator.terminate.assert_not_called()
            reader.assert_not_called()
            self.assertIn("--workstream feature --fresh claude", RecordingHerdrClient.runs[0][1])
            self.assertEqual(RecordingHerdrClient.labels, [("p1", "feature")])

    def test_declined_confirmation_never_launches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, record = self.fixtures(root)
            active = SimpleNamespace(latest_agent="codex", name="feature", workspace_name="default")
            terminator = Mock()
            terminator.terminate.return_value = record
            stack, patches = self.flow_patches([active], terminator)
            with stack, patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                status = confirm_switch_agent(
                    self.environment(str(config_dir), root),
                    lambda agents, current: ("claude", False),
                    lambda _: "n",
                )
            self.assertEqual(status, 0)
            terminator.terminate.assert_not_called()
            self.assertEqual(RecordingHerdrClient.runs, [])

    def test_failure_preserves_popup_and_never_launches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, _ = self.fixtures(root)
            active = SimpleNamespace(latest_agent="codex", name="feature", workspace_name="default")
            terminator = Mock()
            terminator.terminate.side_effect = PluginError("unsafe target")
            stack, patches = self.flow_patches([active], terminator)
            reporter = Mock()
            with stack, patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                status = confirm_switch_agent(
                    self.environment(str(config_dir), root),
                    lambda agents, current: ("claude", False),
                    Mock(return_value="y"), reporter, Mock(),
                )
            self.assertEqual(status, 1)
            self.assertEqual(RecordingHerdrClient.runs, [])
            self.assertIn("Switch agent failed", reporter.call_args.args[0])

    def test_no_record_or_active_run_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, _ = self.fixtures(root)
            LaunchRegistry(config_dir / "launches.json").remove(root, "feature")
            terminator = Mock()
            stack, patches = self.flow_patches([], terminator)
            reporter = Mock()
            with stack, patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                status = confirm_switch_agent(
                    self.environment(str(config_dir), root),
                    lambda agents, current: ("claude", False),
                    Mock(return_value=""), reporter, Mock(),
                )
            self.assertEqual(status, 1)
            self.assertEqual(RecordingHerdrClient.runs, [])
            self.assertIn("expected recorded or certified managed launch", reporter.call_args.args[0])

    def test_records_downstream_switch_uses_recorded_agent_pane(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, _ = self.fixtures(root)
            agent_pane = LaunchRecord("feature", "codex", "w1", "agent-pane", str(root), herdr_session="/tmp/herdr-tests.sock")
            LaunchRegistry(config_dir / "launches.json").save(agent_pane)
            terminator = Mock()
            terminator.terminate.return_value = agent_pane
            active = SimpleNamespace(latest_agent="codex", name="feature", workspace_name="default")
            stack, patches = self.flow_patches([active], terminator)
            with stack, patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                status = confirm_switch_agent(
                    self.environment(str(config_dir), root),
                    lambda agents, current: ("claude", False),
                    lambda _: "y",
                )
            self.assertEqual(status, 0)
            self.assertEqual(RecordingHerdrClient.runs[0][0], "agent-pane")
