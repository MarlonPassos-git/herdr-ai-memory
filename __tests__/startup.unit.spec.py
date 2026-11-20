from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from herdr_ai_memory.models import ActiveRunIdentity, Workstream
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.sessions import HerdrSession
from herdr_ai_memory.startup import StartupRestorer, _is_idle_shell


class FakeHerdr:
    def __init__(self, checkout: Path, idle_agent: bool = True, idle_editor: bool = True):
        self.checkout = checkout
        self.idle_agent = idle_agent
        self.idle_editor = idle_editor
        self.runs = []
        self.neighbors = []
        self.labels = []

    def report_workstream(self, pane_id, name):
        self.labels.append((pane_id, name))

    def list_panes(self, workspace_id):
        return [
            {"pane_id": f"{workspace_id}:p1", "cwd": str(self.checkout)},
            {"pane_id": f"{workspace_id}:p3", "cwd": str(self.checkout)},
        ]

    def neighbor(self, pane_id, direction):
        self.neighbors.append((pane_id, direction))
        return "w1:p1"

    def process_info(self, pane_id):
        idle = self.idle_agent if pane_id == "w1:p3" else self.idle_editor
        if idle:
            # Herdr 0.8 reports the interactive shell as the idle foreground.
            return {"shell_pid": 100, "foreground_process_group_id": 100,
                    "foreground_processes": [{"pid": 100, "name": "bash"}]}
        return {"shell_pid": 100, "foreground_process_group_id": 200,
                "foreground_processes": [{"pid": 200, "name": "codex"}]}

    def run(self, pane_id, command):
        self.runs.append((pane_id, command))


class FakeRepository:
    def __init__(self, rows):
        self.rows = rows

    def list_for(self, scope):
        return self.rows


class FakeApi:
    def __init__(self):
        self.cancelled = []

    def cancel(self, identity):
        self.cancelled.append(identity)


class FakeProcfs:
    def snapshot(self, pid):
        return None


class StartupRestoreTests(unittest.TestCase):
    def test_restore_waits_for_prompt_activity_after_preflight_then_launches_once(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            registry = LaunchRegistry(checkout / 'launches.json')
            registry.save(LaunchRecord('feature', 'codex', 'w1', 'w1:p3', str(checkout),
                                      'default', 'project', 'w1:p1'))
            herdr = FakeHerdr(checkout)
            idle = herdr.process_info('w1:p3')
            prompt = {**idle, 'foreground_processes': [{'pid': 100}, {'pid': 101, 'name': 'git'}]}
            herdr.process_info = Mock(side_effect=[idle, prompt, idle, idle, idle])
            with patch('herdr_ai_memory.pane_readiness.time.sleep'):
                failures = StartupRestorer(herdr, FakeRepository([]), FakeApi(), FakeProcfs(), registry).restore_all()
            self.assertEqual(failures, [])
            self.assertEqual([pane for pane, _ in herdr.runs], ['w1:p3', 'w1:p1'])
            self.assertIn('--workstream feature', herdr.runs[0][1])
            self.assertEqual(herdr.labels, [('w1:p3', 'feature')])

    def test_restore_refuses_a_replaced_shell_or_a_persistently_busy_pane(self):
        for replacement in (False, True):
            with self.subTest(replacement=replacement), tempfile.TemporaryDirectory() as directory:
                checkout = Path(directory)
                registry = LaunchRegistry(checkout / 'launches.json')
                record = LaunchRecord('feature', 'codex', 'w1', 'w1:p3', str(checkout),
                                      'default', 'project', 'w1:p1')
                registry.save(record)
                herdr = FakeHerdr(checkout)
                idle = herdr.process_info('w1:p3')
                changed = {**idle, 'shell_pid': 101} if replacement else {
                    **idle, 'foreground_processes': [{'pid': 200, 'name': 'codex'}]}
                snapshots = iter([idle, changed, changed])
                herdr.process_info = Mock(side_effect=lambda _: next(snapshots))
                with patch('herdr_ai_memory.startup.SHELL_READY_ATTEMPTS', 2), \
                     patch('herdr_ai_memory.pane_readiness.time.sleep'):
                    failures = StartupRestorer(herdr, FakeRepository([]), FakeApi(), FakeProcfs(), registry).restore_all()
                self.assertEqual(len(failures), 1)
                self.assertIn('unchanged shell' if replacement else 'expected idle shell', failures[0])
                self.assertEqual(herdr.runs, [])
                self.assertEqual(registry.all(), [record])

    def test_restore_revalidates_checkout_while_waiting_for_the_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            registry = LaunchRegistry(checkout / 'launches.json')
            registry.save(LaunchRecord('feature', 'codex', 'w1', 'w1:p3', str(checkout),
                                      'default', 'project', 'w1:p1'))
            herdr = FakeHerdr(checkout)
            panes = herdr.list_panes('w1')
            idle = herdr.process_info('w1:p3')
            herdr.process_info = Mock(side_effect=[idle, {**idle, 'foreground_processes': [{'pid': 101}]}])
            herdr.list_panes = Mock(side_effect=[panes, panes, [
                {**pane, 'cwd': str(checkout.parent)} for pane in panes]])
            with patch('herdr_ai_memory.pane_readiness.time.sleep'):
                failures = StartupRestorer(herdr, FakeRepository([]), FakeApi(), FakeProcfs(), registry).restore_all()
            self.assertEqual(len(failures), 1)
            self.assertIn('expected checkout', failures[0])
            self.assertEqual(herdr.runs, [])

    def test_idle_shell_accepts_reported_shell_and_rejects_other_occupants(self):
        idle_shell = {"shell_pid": 7, "foreground_process_group_id": 7,
                      "foreground_processes": [{"pid": 7, "name": "bash"}]}
        idle_empty = {"shell_pid": 7, "foreground_process_group_id": 7,
                      "foreground_processes": []}
        busy = {"shell_pid": 7, "foreground_process_group_id": 7,
                "foreground_processes": [{"pid": 8, "name": "nvim"}]}
        background = {"shell_pid": 7, "foreground_process_group_id": 8,
                      "foreground_processes": [{"pid": 7, "name": "bash"}]}

        self.assertTrue(_is_idle_shell(idle_shell))
        self.assertTrue(_is_idle_shell(idle_empty))
        self.assertFalse(_is_idle_shell(busy))
        self.assertFalse(_is_idle_shell(background))

    def test_cold_restore_migrates_old_record_releases_lease_and_rehydrates(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            registry = LaunchRegistry(checkout / "launches.json")
            registry.save(LaunchRecord(
                "feature", "claude", "w1", "w1:p3", str(checkout), "default", "project",
            ))
            identity = ActiveRunIdentity(
                "run", "workstream", "claude", "test-host:42", checkout, "repo", "tree",
            )
            repository = FakeRepository([
                Workstream("feature", "claude", 1, True, identity, "default", checkout),
            ])
            api = FakeApi()
            herdr = FakeHerdr(checkout)
            restorer = StartupRestorer(herdr, repository, api, FakeProcfs(), registry)

            from unittest.mock import patch
            with patch("herdr_ai_memory.startup.parse_local_lease_pid", return_value=42):
                self.assertEqual(restorer.restore_all(), [])

            self.assertEqual(api.cancelled, [identity])
            self.assertEqual(herdr.neighbors, [("w1:p3", "left")])
            self.assertIn(("w1:p1", "nvim ."), herdr.runs)
            self.assertIn("--workstream feature claude", herdr.runs[0][1])
            self.assertEqual(registry.find(checkout, "feature").editor_pane_id, "w1:p1")

    def test_live_handoff_keeps_running_processes_without_duplicate_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            registry = LaunchRegistry(checkout / "launches.json")
            registry.save(LaunchRecord(
                "feature", "codex", "w1", "w1:p3", str(checkout),
                "default", "project", "w1:p1",
            ))
            herdr = FakeHerdr(checkout, idle_agent=False, idle_editor=False)
            api = FakeApi()
            restorer = StartupRestorer(herdr, FakeRepository([]), api, FakeProcfs(), registry)

            self.assertEqual(restorer.restore_all(), [])

            self.assertEqual(herdr.runs, [])
            self.assertEqual(api.cancelled, [])

    def test_mismatched_pane_checkout_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as other:
            checkout = Path(directory)
            registry = LaunchRegistry(checkout / "launches.json")
            registry.save(LaunchRecord(
                "feature", "codex", "w1", "w1:p3", str(checkout),
                "default", "project", "w1:p1",
            ))
            herdr = FakeHerdr(Path(other))
            restorer = StartupRestorer(
                herdr, FakeRepository([]), FakeApi(), FakeProcfs(), registry,
            )

            failures = restorer.restore_all()

            self.assertEqual(len(failures), 1)
            self.assertIn("expected checkout", failures[0])
            self.assertEqual(herdr.runs, [])

    def test_cold_restore_only_rehydrates_its_own_session_when_ids_collide(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            first = HerdrSession("first", "/tmp/first/herdr.sock")
            second = HerdrSession("second", "/tmp/second/herdr.sock")
            path = checkout / "launches.json"
            for session in (first, second):
                LaunchRegistry(path, session).save(LaunchRecord(
                    session.name, "codex", "w1", "w1:p3", str(checkout),
                    "default", "project", "w1:p1", session.socket_path))
            registry = LaunchRegistry(path, first)
            herdr = FakeHerdr(checkout)
            self.assertEqual(StartupRestorer(herdr, FakeRepository([]), FakeApi(), FakeProcfs(), registry).restore_all(), [])
            self.assertEqual(len(herdr.runs), 2)
            self.assertIn("--workstream first", herdr.runs[0][1])
            self.assertEqual(len(LaunchRegistry(path).all()), 2)

    def test_cold_restore_preserves_unassigned_legacy_records_without_launching(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            path = checkout / "launches.json"
            old = LaunchRecord("feature", "codex", "w1", "w1:p3", str(checkout))
            LaunchRegistry(path).save(old)
            registry = LaunchRegistry(path, HerdrSession("first", "/tmp/first/herdr.sock"))
            herdr = FakeHerdr(checkout)
            failures = StartupRestorer(herdr, FakeRepository([]), FakeApi(), FakeProcfs(), registry).restore_all()
            self.assertEqual(failures, [])
            self.assertEqual(herdr.runs, [])
            self.assertEqual(LaunchRegistry(path).all(), [old])
