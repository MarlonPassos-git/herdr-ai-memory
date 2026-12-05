import socket
import sqlite3
import subprocess
import tempfile
import time
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.commands import HerdrClient
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import Selection
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.selector import WorkstreamSelector
from herdr_ai_memory.switch_workstream import confirm_switch_workstream

PROJECT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001").bytes


SCHEMA = """
CREATE TABLE workspaces (id BLOB, name TEXT);
CREATE TABLE projects (id BLOB, workspace_id BLOB, name TEXT,
                       canonical_name TEXT DEFAULT '', legacy_name TEXT DEFAULT '');
CREATE TABLE workstreams (id BLOB, workspace_id BLOB, project_id BLOB, repo_fingerprint TEXT,
                          worktree_fingerprint TEXT, name TEXT, cwd TEXT, selected_at INTEGER,
                          updated_at INTEGER);
CREATE TABLE workstream_native_sessions (workstream_id BLOB, agent_kind TEXT, is_current INTEGER,
                                         updated_at INTEGER, native_session_id TEXT);
CREATE TABLE managed_runs (id BLOB, workstream_id BLOB, agent_kind TEXT, lease_owner TEXT,
                           state TEXT, lease_expires_at INTEGER, started_at INTEGER,
                           native_session_id TEXT, scope_by_id INTEGER DEFAULT 0);
"""


class QueueExecutor:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = []

    def __call__(self, arguments, **options):
        self.calls.append((arguments, options))
        output = next(self.outputs)
        return subprocess.CompletedProcess(arguments, 0, output, "")


class SwitchWorkstreamFlowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config_dir = self.root / "config"
        self.config_dir.mkdir()
        self.database = self.root / "memory.sqlite"
        self.connection = sqlite3.connect(self.database)
        self.addCleanup(self.connection.close)
        self.connection.executescript(SCHEMA)
        self.connection.execute("INSERT INTO workspaces VALUES (?, ?)", (b"w", "team"))
        self.connection.execute("INSERT INTO projects (id, workspace_id, name) VALUES (?, ?, ?)", (PROJECT_ID, b"w", "project"))
        (self.root / ".ai-memory.toml").write_text('workspace = "team"\nproject = "project"\n')
        self.insert_workstream("source", active=True)
        self.insert_workstream("next")
        (self.config_dir / "config.toml").write_text(f'database_path = "{self.database}"\n')
        self.registry = LaunchRegistry(self.config_dir / "launches.json")
        self.record = LaunchRecord("source", "codex", "w1", "agent-pane", str(self.root),
                                   "team", "project", "editor-pane", "/tmp/herdr-tests.sock")
        self.registry.save(self.record)
        self.environment = {
            "HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock",
            "CODEX_HOME": str(self.root / "codex-home"),
            "HERDR_PLUGIN_CONFIG_DIR": str(self.config_dir), "HERDR_BIN_PATH": "herdr-test",
            "HERDR_AI_MEMORY_SOURCE_WORKSPACE": "w1", "HERDR_AI_MEMORY_SOURCE_TAB": "t1",
            "HERDR_AI_MEMORY_SOURCE_PANE": "editor-pane",
            "HERDR_AI_MEMORY_SOURCE_CWD": str(self.root),
        }
        self.events = []
        self.client = Mock(spec=HerdrClient)
        self.client.executable = "herdr-test"
        self.client.list_panes.return_value = [
            {"pane_id": "agent-pane", "cwd": str(self.root)},
            {"pane_id": "editor-pane", "cwd": str(self.root)},
        ]
        self.client.process_info.return_value = {
            "shell_pid": 100, "foreground_process_group_id": 100,
            "foreground_processes": [{"pid": 100}],
        }
        self.client.process_info.side_effect = lambda pane: (
            {"shell_pid": 200, "foreground_process_group_id": 201,
             "foreground_processes": [{"pid": 201, "name": "nvim"}]}
            if pane == "editor-pane" else self.client.process_info.return_value
        )
        self.client.neighbor.return_value = "editor-pane"
        self.client.run.side_effect = lambda pane, command: self.events.append((pane, command))
        self.terminator = Mock()
        self.terminator.terminate.side_effect = self.finalize_source
        self.reporter, self.waiter = Mock(), Mock()
        patches = (
            patch("herdr_ai_memory.switch_workstream.resolve_picker_harnesses",
                  return_value=("codex", "claude")),
            patch("herdr_ai_memory.switch_workstream.require_executables"),
            patch("herdr_ai_memory.switch_workstream.HerdrClient", return_value=self.client),
            patch("herdr_ai_memory.pane_actions.HerdrClient", return_value=self.client),
            patch("herdr_ai_memory.pane_actions.RunTerminator", return_value=self.terminator),
        )
        for boundary in patches:
            boundary.start()
            self.addCleanup(boundary.stop)

    def insert_workstream(self, name, active=False, checkout=None):
        identifier = uuid.uuid5(uuid.NAMESPACE_OID, name).bytes
        self.connection.execute(
            "INSERT INTO workstreams VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (identifier, b"w", PROJECT_ID, "repo", "tree", name, str(checkout or self.root), 1, 1),
        )
        if active:
            self.activate(name)
        self.connection.commit()

    def activate(self, name):
        self.connection.execute(
            "INSERT INTO managed_runs (id, workstream_id, agent_kind, lease_owner, state, lease_expires_at, started_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (uuid.uuid4().bytes, uuid.uuid5(uuid.NAMESPACE_OID, name).bytes,
             "codex", f"{socket.gethostname()}:7", "active",
             time.time_ns() // 1_000 + 3_600_000_000, 1),
        )
        self.connection.commit()

    def finalize_source(self, workstream, checkout, workspace_id, *, retain_launch=False):
        self.events.append(("terminate", workstream.name))
        if not retain_launch:
            self.registry.remove(checkout, workstream.name)
        elif self.registry.find(checkout, workstream.name) is None:
            self.registry.save(self.record)
        return self.record

    def run_switch(self, outputs=("enter\nnext\tNext\n",), reader=None,
                   input_reader=lambda _: "new-task", selector=None):
        self.executor = QueueExecutor(outputs)
        picker = selector if selector is not None else WorkstreamSelector(
            self.executor, input_reader, agents=("codex", "claude"), switch_mode=True,
        )
        self.reader = reader if reader is not None else Mock(return_value="y")
        return confirm_switch_workstream(self.environment, picker, self.reader,
                                         self.reporter, self.waiter)

    def test_switch_resumes_destination_in_agent_pane_and_replaces_provenance(self):
        before = self.database.read_bytes()
        self.assertEqual(self.run_switch(), 0)
        self.client.report_workstream.assert_called_once_with('agent-pane', 'next')
        self.assertEqual(self.events[0], ("terminate", "source"))
        pane, command = self.events[1]
        self.assertEqual(pane, "agent-pane")
        self.assertIn("--workstream next codex", command)
        self.assertNotIn("--fresh", command)
        self.assertIn("--workspace team --project project", command)
        self.assertEqual(self.registry.all(), [replace(self.record, workstream_name="next")])
        self.client.split.assert_not_called()
        self.assertNotIn("source\t", self.executor.calls[0][1]["input"])
        self.assertEqual(self.database.read_bytes(), before)

    def test_switch_explains_when_the_current_workstream_is_the_only_one(self):
        self.connection.execute("DELETE FROM workstreams WHERE name = 'next'")
        self.connection.commit()

        self.assertEqual(self.run_switch(("q\n__new__\tNew\n",)), 0)

        picker_input = self.executor.calls[0][1]["input"]
        self.assertIn("No other workstreams in this checkout", picker_input)
        self.assertIn("New workstream", picker_input)
        self.assertEqual(self.registry.all(), [self.record])
        self.assertEqual(self.events, [])

    def test_new_workstream_can_choose_another_agent_without_changing_layout(self):
        outputs = ("a\n__new__\tNew\n", "claude\tClaude Code\n", "n\n__new__\tNew\n")
        self.assertEqual(self.run_switch(outputs), 0)
        self.assertIn("--new new-task claude", self.events[1][1])
        target = self.registry.find(self.root, "new-task")
        self.assertEqual((target.agent, target.pane_id, target.editor_pane_id),
                         ("claude", "agent-pane", "editor-pane"))
        self.assertIsNone(self.registry.find(self.root, "source"))

    def test_fresh_toggle_applies_to_existing_destination(self):
        self.assertEqual(self.run_switch(("f\nnext\tNext\n", "enter\nnext\tNext\n")), 0)
        self.assertIn("--workstream next --fresh codex", self.events[1][1])

    def test_finished_source_switches_without_confirmation_or_termination(self):
        self.connection.execute("UPDATE managed_runs SET state = 'finished'")
        self.connection.commit()
        self.assertEqual(self.run_switch(), 0)
        self.terminator.terminate.assert_not_called()
        self.reader.assert_not_called()
        self.assertEqual(self.events[0][0], "agent-pane")

    def test_picker_cancel_and_declined_confirmation_preserve_source(self):
        for output, answer in (("q\nnext\tNext\n", "y"), ("enter\nnext\tNext\n", "n")):
            with self.subTest(output=output, answer=answer):
                self.assertEqual(self.run_switch((output,), reader=Mock(return_value=answer)), 0)
                self.assertEqual(self.events, [])
                self.assertEqual(self.registry.all(), [self.record])

    def test_cancelling_new_name_leaves_source_running(self):
        self.assertEqual(self.run_switch(("n\n__new__\tNew\n",),
                                         input_reader=Mock(side_effect=KeyboardInterrupt)), 0)
        self.assertEqual(self.events, [])
        self.assertEqual(self.registry.all(), [self.record])

    def test_destination_in_use_is_rejected_before_source_termination(self):
        self.activate("next")
        selector = Mock(choose=Mock(return_value=Selection("resume", "next")))
        self.assertEqual(self.run_switch(selector=selector), 1)
        self.assertEqual(self.events, [])
        self.assertIn("already active", self.reporter.call_args.args[0])

    def test_destination_activated_during_confirmation_is_rejected(self):
        def reader(_):
            self.activate("next")
            return "y"

        self.assertEqual(self.run_switch(reader=reader), 1)
        self.assertEqual(self.events, [])
        self.assertEqual(self.registry.all(), [self.record])

    def test_destination_owned_by_another_pane_is_preserved(self):
        target = replace(self.record, workstream_name="next", workspace_id="w2", pane_id="other-pane")
        self.registry.save(target)
        self.assertEqual(self.run_switch(), 1)
        self.assertEqual(self.events, [])
        self.assertEqual(self.registry.find(self.root, "next"), target)
        self.assertIn("already owns pane", self.reporter.call_args.args[0])

    def test_destination_in_another_server_is_rejected(self):
        self.registry.save(replace(self.record, workstream_name="next",
                                   herdr_session="/tmp/another-herdr.sock"))
        self.assertEqual(self.run_switch(), 1)
        self.assertEqual(self.events, [])
        self.assertIn("another Herdr session", self.reporter.call_args.args[0])

    def test_duplicate_new_name_is_rejected_before_source_termination(self):
        selector = Mock(choose=Mock(return_value=Selection("new", "next")))
        self.assertEqual(self.run_switch(selector=selector), 1)
        self.assertEqual(self.events, [])
        self.assertIn("duplicate name", self.reporter.call_args.args[0])

    def test_linked_checkout_is_absent_and_cannot_be_selected(self):
        linked = self.root / "linked"
        linked.mkdir()
        self.insert_workstream("linked-task", checkout=linked)
        selector = Mock(choose=Mock(return_value=Selection("resume", "linked-task", checkout_root=linked)))
        self.assertEqual(self.run_switch(selector=selector), 1)
        offered = selector.choose.call_args.args[0]
        self.assertEqual([row.name for row in offered], ["next"])
        self.assertEqual(self.events, [])

    def test_source_identity_change_during_confirmation_aborts_switch(self):
        def change_run(_):
            self.connection.execute("UPDATE managed_runs SET lease_owner = 'host:8'")
            self.connection.commit()
            return "y"

        self.assertEqual(self.run_switch(reader=change_run), 1)
        self.assertEqual(self.events, [])
        self.assertIn("source run changed", self.reporter.call_args.args[0])

    def test_termination_failure_preserves_source_and_error_notice(self):
        self.terminator.terminate.side_effect = PluginError("unsafe pane")
        self.assertEqual(self.run_switch(), 1)
        self.assertEqual(self.events, [])
        self.assertEqual(self.registry.all(), [self.record])
        self.waiter.assert_called_once()

    def test_command_submission_failure_keeps_inactive_source_recoverable(self):
        self.client.run.side_effect = PluginError("submission failed")
        self.assertEqual(self.run_switch(), 1)
        self.assertEqual(self.events, [("terminate", "source")])
        self.assertEqual(self.registry.all(), [self.record])

    def test_occupied_or_wrong_checkout_pane_never_receives_a_launch(self):
        self.connection.execute("UPDATE managed_runs SET state = 'finished'")
        self.connection.commit()
        self.client.process_info.return_value["foreground_process_group_id"] = 200
        self.assertEqual(self.run_switch(), 1)
        self.assertEqual(self.events, [])
        self.assertIn("idle shell", self.reporter.call_args.args[0])
        self.client.list_panes.return_value[0]["cwd"] = str(self.config_dir)
        self.assertEqual(self.run_switch(), 1)
        self.assertEqual(self.events, [])
        self.assertIn("expected checkout", self.reporter.call_args.args[0])

    def test_new_destination_also_requires_an_idle_owned_pane(self):
        self.connection.execute("UPDATE managed_runs SET state = 'finished'")
        self.connection.commit()
        self.client.process_info.return_value["foreground_process_group_id"] = 200
        self.assertEqual(self.run_switch(("n\n__new__\tNew\n",)), 1)
        self.assertEqual(self.events, [])
        self.assertEqual(self.registry.all(), [self.record])

    def test_inactive_legacy_record_cannot_launch_without_server_certification(self):
        self.registry.remove(self.root, "source")
        self.registry.save(replace(self.record, herdr_session=None))
        self.connection.execute("UPDATE managed_runs SET state = 'finished'")
        self.connection.commit()
        self.assertEqual(self.run_switch(), 1)
        self.assertEqual(self.events, [])
        self.assertIn("legacy launch", self.reporter.call_args.args[0])

    def test_unrecorded_active_source_is_recovered_using_its_database_scope(self):
        self.registry.remove(self.root, "source")
        procfs = Mock()
        procfs.snapshot.return_value = Mock(pid=7, cwd=self.root, process_group=100)
        procfs.descends_from.return_value = True
        self.client.process_info.side_effect = lambda pane: {
            "shell_pid": 100, "foreground_process_group_id": 100 if pane == "agent-pane" else 200,
            "foreground_processes": [{"pid": 100}],
        }
        with patch("herdr_ai_memory.pane_actions.ProcfsInspector", return_value=procfs):
            self.assertEqual(self.run_switch(), 0)
        self.terminator.terminate.assert_called_once()
        self.assertIn("--workspace team --project project", self.events[1][1])
        self.assertEqual(self.registry.all(), [replace(self.record, workstream_name="next")])

    def test_missing_source_fails_before_showing_picker(self):
        self.registry.remove(self.root, "source")
        self.connection.execute("UPDATE managed_runs SET state = 'finished'")
        self.connection.commit()
        selector = Mock()
        self.assertEqual(self.run_switch(selector=selector), 1)
        selector.choose.assert_not_called()
        self.assertEqual(self.events, [])

    def test_explicit_choice_reopens_unassigned_idle_agent_pane_without_affecting_other_runs(self):
        self.registry.remove(self.root, "source")
        self.connection.execute("UPDATE managed_runs SET state = 'finished'")
        self.connection.commit()
        self.insert_workstream("other", active=True)
        self.environment["HERDR_AI_MEMORY_SOURCE_PANE"] = "agent-pane"
        before = self.database.read_bytes()
        self.assertEqual(self.run_switch(), 0)
        self.terminator.terminate.assert_not_called()
        self.reader.assert_not_called()
        self.assertEqual(self.events[0][0], "agent-pane")
        self.assertEqual(self.registry.all(), [replace(self.record, workstream_name="next")])
        self.assertEqual(self.database.read_bytes(), before)

    def test_unassigned_idle_agent_pane_can_create_a_new_workstream(self):
        self.registry.remove(self.root, "source")
        self.environment["HERDR_AI_MEMORY_SOURCE_PANE"] = "agent-pane"
        self.assertEqual(self.run_switch(("n\n__new__\tNew\n",)), 0)
        self.terminator.terminate.assert_not_called()
        self.assertIn("--new new-task codex", self.events[0][1])
        self.assertEqual(self.registry.find(self.root, "new-task").editor_pane_id, "editor-pane")

    def test_cancelling_unassigned_idle_pane_keeps_registry_unchanged(self):
        self.registry.remove(self.root, "source")
        self.environment["HERDR_AI_MEMORY_SOURCE_PANE"] = "agent-pane"
        self.assertEqual(self.run_switch(("q\nnext\tNext\n",)), 0)
        self.assertEqual(self.events, [])
        self.assertEqual(self.registry.all(), [])

    def test_unassigned_idle_shell_requires_an_editor_in_the_same_checkout(self):
        self.registry.remove(self.root, "source")
        self.environment["HERDR_AI_MEMORY_SOURCE_PANE"] = "agent-pane"
        self.client.list_panes.return_value[1]["cwd"] = str(self.config_dir)
        self.assertEqual(self.run_switch(), 1)
        self.assertEqual(self.events, [])
        self.assertEqual(self.registry.all(), [])

    def test_default_picker_uses_current_agent_and_switch_controls(self):
        picker = Mock(choose=Mock(return_value=Selection("cancel")))
        with patch("herdr_ai_memory.switch_workstream.WorkstreamSelector", return_value=picker) as factory:
            status = confirm_switch_workstream(self.environment)
        self.assertEqual(status, 0)
        self.assertEqual(factory.call_args.kwargs,
                         {"agents": ("codex", "claude"), "initial_agent": "codex", "switch_mode": True,
                          "profiles_home": self.root / "codex-home"})
