from pathlib import Path
from unittest.mock import Mock, patch
import tempfile
import unittest

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import ActiveRunIdentity, ProjectScope, Workstream
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.restart_fresh import confirm_restart_fresh


class RecordingHerdrClient:
    runs = []

    def __init__(self, executable):
        self.executable = executable

    def run(self, pane_id, command):
        self.runs.append((pane_id, command))


class RestartFreshFlowTests(unittest.TestCase):
    def setUp(self):
        RecordingHerdrClient.runs = []

    def environment(self, config_dir: str, checkout: Path) -> dict[str, str]:
        return {
            "HERDR_PLUGIN_CONFIG_DIR": config_dir, "HERDR_BIN_PATH": "herdr-test",
            "HERDR_AI_MEMORY_SOURCE_WORKSPACE": "w1", "HERDR_AI_MEMORY_SOURCE_TAB": "t1",
            "HERDR_AI_MEMORY_SOURCE_PANE": "p1",
            "HERDR_AI_MEMORY_SOURCE_CWD": str(checkout),
        }

    def fixtures(self, root: Path):
        config_dir = root / "config"
        config_dir.mkdir()
        (config_dir / "config.toml").write_text(f'database_path = "{root / "memory.sqlite"}"\n')
        record = LaunchRecord("feature", "codex", "w1", "p1", str(root))
        LaunchRegistry(config_dir / "launches.json").save(record)
        identity = ActiveRunIdentity("run", "stream", "codex", "host:10", root, "repo", "tree")
        return config_dir, Workstream("feature", "codex", 1, True, identity)

    def test_finalizes_then_relaunches_fresh_in_same_pane(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            terminator = Mock()
            patches = self.flow_patches(root, workstream, terminator)
            with patches[0], patches[1], patches[2], patches[3]:
                status = confirm_restart_fresh(self.environment(str(config_dir), root), lambda _: "y")
            self.assertEqual(status, 0)
            terminator.terminate.assert_called_once()
            self.assertEqual(RecordingHerdrClient.runs[0][0], "p1")
            self.assertIn("--workstream feature --fresh codex", RecordingHerdrClient.runs[0][1])

    def test_finalization_failure_never_relaunches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            terminator = Mock()
            terminator.terminate.side_effect = PluginError("lease failure")
            answers = iter(("y", ""))
            patches = self.flow_patches(root, workstream, terminator)
            with patches[0], patches[1], patches[2], patches[3]:
                status = confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: next(answers), Mock())
            self.assertEqual(status, 1)
            self.assertEqual(RecordingHerdrClient.runs, [])

    def test_already_finished_run_relaunches_idempotently(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, _ = self.fixtures(root)
            finished = Workstream("feature", "codex", 1, False, None)
            terminator = Mock()
            patches = self.flow_patches(root, finished, terminator)
            with patches[0], patches[1], patches[2], patches[3]:
                status = confirm_restart_fresh(self.environment(str(config_dir), root), lambda _: "Y")
            self.assertEqual(status, 0)
            terminator.terminate.assert_not_called()
            self.assertIn("--fresh codex", RecordingHerdrClient.runs[0][1])

    def flow_patches(self, root, workstream, terminator):
        repository = Mock(return_value=Mock(list_for=Mock(return_value=[workstream])))
        return (
            patch("herdr_ai_memory.restart_fresh.resolve_scope",
                  return_value=ProjectScope("default", "project", root)),
            patch("herdr_ai_memory.restart_fresh.WorkstreamRepository", repository),
            patch("herdr_ai_memory.restart_fresh.RunTerminator", return_value=terminator),
            patch("herdr_ai_memory.restart_fresh.HerdrClient", RecordingHerdrClient),
        )
