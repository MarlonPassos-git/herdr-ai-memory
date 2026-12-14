import socket
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.agents import HARNESS_EXECUTABLES
from herdr_ai_memory.codex_profiles import prepare_profiles
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import ActiveRunIdentity, Workstream
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.restart_fresh import confirm_restart_fresh


class RecordingHerdrClient:
    runs = []
    labels = []
    checkout = None
    pane_id = "p1"
    busy = False

    def __init__(self, executable, session=None):
        self.executable = executable

    def run(self, pane_id, command):
        self.runs.append((pane_id, command))

    def report_workstream(self, pane_id, name, *, profiles=None):
        self.labels.append((pane_id, name))

    def process_info(self, pane_id):
        return {"pane_id": pane_id, "shell_pid": 100,
                "foreground_process_group_id": 10 if self.busy else 100,
                "foreground_processes": [{"pid": 11 if self.busy else 100}]}

    def list_panes(self, workspace_id):
        return [{"pane_id": self.pane_id, "workspace_id": workspace_id, "cwd": str(self.checkout)}]


class RecoverableProcfs:
    def __init__(self, checkout):
        self.checkout = checkout

    def snapshot(self, pid):
        return Mock(pid=pid, process_group=10, cwd=self.checkout)

    def descends_from(self, pid, ancestor):
        return (pid, ancestor) == (10, 100)


class RestartFreshFlowTests(unittest.TestCase):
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
        config_dir = root / "config"
        config_dir.mkdir()
        (config_dir / "config.toml").write_text(f'database_path = "{root / "memory.sqlite"}"\n')
        record = LaunchRecord("feature", "codex", "w1", "p1", str(root), herdr_session="/tmp/herdr-tests.sock")
        LaunchRegistry(config_dir / "launches.json").save(record)
        owner = f"{socket.gethostname()}:10"
        identity = ActiveRunIdentity("run", "stream", "codex", owner, root, "repo", "tree")
        return config_dir, Workstream("feature", "codex", 1, True, identity)

    def test_finalizes_then_relaunches_fresh_in_same_pane(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            terminator = Mock()
            patches = self.flow_patches(root, workstream, terminator)
            terminator.terminate.return_value = replace(
                terminator.terminate.return_value, ai_memory_workspace="default", ai_memory_project="project",
            )
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                status = confirm_restart_fresh(self.environment(str(config_dir), root), lambda _: "y")
            self.assertEqual(status, 0)
            terminator.terminate.assert_called_once()
            self.assertEqual(RecordingHerdrClient.runs[0][0], "p1")
            self.assertEqual(RecordingHerdrClient.labels, [("p1", "feature")])
            self.assertIn("--project project --workstream feature --or-new --fresh codex", RecordingHerdrClient.runs[0][1])

    def test_profile_recovery_must_be_approved_before_termination_and_saved_on_relaunch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            (root / "a.config.toml").write_text('plugins."example@local".enabled = true')
            (root / "b.config.toml").write_text('model = "fixture"')
            profiles = prepare_profiles(root, ("a", "b"))
            path = root / f"{profiles.identifier}.config.toml"
            path.write_text(path.read_text().replace("true", "false"))
            registry = LaunchRegistry(config_dir / "launches.json")
            record = replace(registry.find(root, "feature"), codex_profiles=profiles)
            registry.save(record)
            terminator = Mock()
            patches = self.flow_patches(root, workstream, terminator)
            terminator.terminate.return_value = record
            answers = iter(["y", "n", "y", "y"])
            env = self.environment(str(config_dir), root)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patch(
                    "herdr_ai_memory.codex_profiles.validate_profiles"):
                self.assertEqual(confirm_restart_fresh(env, lambda _: next(answers)), 0)
                terminator.terminate.assert_not_called()
                self.assertEqual(registry.find(root, "feature"), record)
                self.assertEqual(confirm_restart_fresh(env, lambda _: next(answers)), 0)
            terminator.terminate.assert_called_once()
            recovered = registry.find(root, "feature").codex_profiles
            self.assertNotEqual(recovered.identifier, profiles.identifier)
            self.assertIn(recovered.identifier, RecordingHerdrClient.runs[0][1])
            self.assertIn("false", path.read_text())

    def test_finalization_failure_never_relaunches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            terminator = Mock()
            terminator.terminate.side_effect = PluginError("lease failure")
            patches = self.flow_patches(root, workstream, terminator)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                status = confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: "y", Mock(),
                    waiter=lambda _: "")
            self.assertEqual(status, 1)
            self.assertEqual(RecordingHerdrClient.runs, [])

    def test_already_finished_run_relaunches_idempotently(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, _ = self.fixtures(root)
            finished = Workstream("feature", "codex", 1, False, None)
            terminator = Mock()
            patches = self.flow_patches(root, finished, terminator)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                status = confirm_restart_fresh(self.environment(str(config_dir), root), lambda _: "Y")
            self.assertEqual(status, 0)
            terminator.terminate.assert_not_called()
            self.assertIn("--fresh codex", RecordingHerdrClient.runs[0][1])

    def test_finished_source_restarts_while_another_workspace_run_is_active(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, source = self.fixtures(root)
            other = replace(source, name="other")
            terminator = Mock()
            patches = self.flow_patches(root, other, terminator)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                status = confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: "y", Mock(), Mock(),
                )
            self.assertEqual(status, 0)
            terminator.terminate.assert_not_called()
            self.assertIn("--workstream feature --fresh codex", RecordingHerdrClient.runs[0][1])

    def test_finished_run_waits_for_prompt_before_relaunch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            finished = replace(workstream, active=False, active_run=None)
            terminator = Mock()
            patches = self.flow_patches(root, finished, terminator)
            idle = RecordingHerdrClient("herdr-test").process_info("p1")
            preparing = {**idle, "foreground_processes": [{"pid": 100}, {"pid": 101}]}
            with patches[0], patches[1], patches[2], patches[3], patches[4], \
                 patch.object(RecordingHerdrClient, "process_info", side_effect=[preparing, idle, idle]), \
                 patch("herdr_ai_memory.pane_readiness.time.sleep"):
                status = confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: "y", Mock(), Mock(),
                )
            self.assertEqual(status, 0)
            terminator.terminate.assert_not_called()
            self.assertEqual(len(RecordingHerdrClient.runs), 1)
            self.assertIn("--workstream feature --fresh codex", RecordingHerdrClient.runs[0][1])

    def test_relaunch_waits_when_prompt_becomes_busy_before_submission(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            terminator = Mock()
            patches = self.flow_patches(root, workstream, terminator)
            idle = RecordingHerdrClient("herdr-test").process_info("p1")
            preparing = {**idle, "foreground_processes": [{"pid": 100}, {"pid": 101}]}
            with patches[0], patches[1], patches[2], patches[3], patches[4], \
                 patch.object(RecordingHerdrClient, "process_info", side_effect=[idle, idle, preparing, idle]), \
                 patch("herdr_ai_memory.pane_readiness.time.sleep"):
                status = confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: "y", Mock(), Mock(),
                )
            self.assertEqual(status, 0)
            terminator.terminate.assert_called_once()
            self.assertEqual(len(RecordingHerdrClient.runs), 1)
            self.assertIn("--workstream feature --fresh codex", RecordingHerdrClient.runs[0][1])

    def test_finished_run_keeps_occupied_pane_untouched_after_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            finished = replace(workstream, active=False, active_run=None)
            terminator = Mock()
            patches = self.flow_patches(root, finished, terminator)
            busy = {"shell_pid": 100, "foreground_process_group_id": 200,
                    "foreground_processes": [{"pid": 200}]}
            reporter = Mock()
            with patches[0], patches[1], patches[2], patches[3], patches[4], \
                 patch.object(RecordingHerdrClient, "process_info", return_value=busy), \
                 patch("herdr_ai_memory.pane_readiness.time.sleep"):
                status = confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: "y", reporter, Mock(),
                )
            self.assertEqual(status, 1)
            terminator.terminate.assert_not_called()
            self.assertEqual(RecordingHerdrClient.runs, [])
            self.assertIn("expected idle shell", reporter.call_args.args[0])
            self.assertIsNotNone(LaunchRegistry(config_dir / "launches.json").find(root, "feature"))

    def test_submission_failure_keeps_finalized_launch_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            registry = LaunchRegistry(config_dir / "launches.json")
            record = registry.find(root, "feature")
            terminator = Mock()

            def terminate(row, checkout, workspace_id, *, retain_launch=False):
                if not retain_launch:
                    registry.remove(checkout, row.name)
                return record

            terminator.terminate.side_effect = terminate
            patches = self.flow_patches(root, workstream, terminator)
            with patches[0], patches[1], patches[2], patches[3], patches[4], \
                 patch.object(RecordingHerdrClient, "run", side_effect=PluginError("command failed")):
                status = confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: "y", Mock(), Mock(),
                )
            self.assertEqual(status, 1)
            self.assertEqual(registry.find(root, "feature"), record)
            self.assertEqual(RecordingHerdrClient.runs, [])

            finished = replace(workstream, active=False, active_run=None)
            patches = self.flow_patches(root, finished, terminator)
            terminator.terminate.reset_mock()
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                self.assertEqual(confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: "y", Mock(), Mock(),
                ), 0)
            terminator.terminate.assert_not_called()
            self.assertEqual(RecordingHerdrClient.runs[0][0], "p1")

    def test_recorded_stale_lease_relaunches_when_wrapper_is_already_gone(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            terminator = Mock()
            missing_procfs = Mock(snapshot=Mock(return_value=None))
            patches = self.flow_patches(root, workstream, terminator, missing_procfs)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                status = confirm_restart_fresh(self.environment(str(config_dir), root), lambda _: "y")
            self.assertEqual(status, 0)
            missing_procfs.snapshot.assert_not_called()
            self.assertIn("--fresh codex", RecordingHerdrClient.runs[0][1])

    def test_unregistered_workspace_run_is_adopted_and_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            LaunchRegistry(config_dir / "launches.json").remove(root, "feature")
            workstream = Workstream("default", "codex", 1, True,
                                    workstream.active_run, "eengs-6426")
            terminator = Mock()
            patches = self.flow_patches(root, workstream, terminator)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                status = confirm_restart_fresh(self.environment(str(config_dir), root), lambda _: "y")
            self.assertEqual(status, 0)
            terminator.terminate.assert_called_once()
            self.assertIn("--workspace eengs-6426 --workstream default --fresh codex",
                          RecordingHerdrClient.runs[0][1])

    def test_supported_agents_restart_in_original_pane_when_focus_is_elsewhere(self):
        for agent in HARNESS_EXECUTABLES:
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                config_dir, workstream = self.fixtures(root)
                registry = LaunchRegistry(config_dir / "launches.json")
                registry.remove(root, "feature")
                registry.save(LaunchRecord("feature", agent, "w1", "agent-pane", str(root), herdr_session="/tmp/herdr-tests.sock"))
                identity = ActiveRunIdentity(
                    workstream.active_run.run_id, workstream.active_run.workstream_id,
                    agent, workstream.active_run.lease_owner, root, "repo", "tree",
                )
                workstream = Workstream("feature", agent, 1, True, identity)
                terminator = Mock()
                patches = self.flow_patches(root, workstream, terminator, target_pane="agent-pane")
                with patches[0], patches[1], patches[2], patches[3], patches[4]:
                    status = confirm_restart_fresh(
                        self.environment(str(config_dir), root), lambda _: "y",
                    )
                self.assertEqual(status, 0)
                pane_id, command = RecordingHerdrClient.runs[-1]
                self.assertEqual(pane_id, "agent-pane")
                self.assertIn(f"--workstream feature --fresh {agent}", command)

    def test_focus_outside_agent_pane_refuses_ambiguous_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir, workstream = self.fixtures(root)
            registry = LaunchRegistry(config_dir / "launches.json")
            registry.remove(root, "feature")
            registry.save(LaunchRecord("feature", "codex", "w1", "agent-pane", str(root), herdr_session="/tmp/herdr-tests.sock"))
            registry.save(LaunchRecord("other", "claude", "w1", "other-pane", str(root), herdr_session="/tmp/herdr-tests.sock"))
            terminator = Mock()
            reporter = Mock()
            patches = self.flow_patches(root, workstream, terminator)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                status = confirm_restart_fresh(
                    self.environment(str(config_dir), root), lambda _: "y", reporter,
                    waiter=lambda _: "",
                )
            self.assertEqual(status, 1)
            terminator.terminate.assert_not_called()
            self.assertEqual(RecordingHerdrClient.runs, [])
            self.assertIn("expected exactly one run for checkout", reporter.call_args.args[0])

    def flow_patches(self, root, workstream, terminator, procfs=None, target_pane="p1"):
        RecordingHerdrClient.checkout = root
        RecordingHerdrClient.pane_id = target_pane
        RecordingHerdrClient.busy = not LaunchRegistry(root / "config" / "launches.json").find(root, "feature")
        active_runs = [workstream] if workstream.active else []
        repository = Mock(return_value=Mock(active_for_checkout=Mock(return_value=active_runs)))
        terminator.terminate.return_value = LaunchRecord(
            workstream.name, workstream.latest_agent or "codex", "w1", target_pane,
            str(root), workstream.workspace_name,
         herdr_session="/tmp/herdr-tests.sock")
        if terminator.terminate.side_effect is None:
            def terminate(*args, **kwargs):
                RecordingHerdrClient.busy = False
                return terminator.terminate.return_value
            terminator.terminate.side_effect = terminate
        return (
            patch("herdr_ai_memory.restart_fresh.WorkstreamRepository", repository),
            patch("herdr_ai_memory.pane_actions.RunTerminator", return_value=terminator),
            patch("herdr_ai_memory.pane_actions.HerdrClient", RecordingHerdrClient),
            patch("herdr_ai_memory.pane_actions.ProcfsInspector",
                  return_value=procfs or RecoverableProcfs(root)),
            patch("herdr_ai_memory.pane_actions.AiMemoryRunClient"),
        )
