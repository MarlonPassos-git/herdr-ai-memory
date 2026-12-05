import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.bootstrap import _prepare_workspace
from herdr_ai_memory.database import WorkstreamRepository
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import ProjectScope
from herdr_ai_memory.projects import (
    ProjectSelectionCancelled,
    ProjectSelectionRequired,
    choose_project,
    resolve_project_scope,
)
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.sessions import HerdrSession
from herdr_ai_memory.startup import StartupRestorer

SCHEMA = """
CREATE TABLE workspaces (id BLOB, name TEXT);
CREATE TABLE projects (id BLOB, workspace_id BLOB, name TEXT,
                       canonical_name TEXT DEFAULT '', legacy_name TEXT DEFAULT '');
CREATE TABLE workstreams (id BLOB, workspace_id BLOB, project_id BLOB, repo_fingerprint TEXT,
 worktree_fingerprint TEXT, name TEXT, cwd TEXT, selected_at INTEGER, updated_at INTEGER);
CREATE TABLE workstream_native_sessions (workstream_id BLOB, agent_kind TEXT, is_current INTEGER,
 updated_at INTEGER, native_session_id TEXT);
CREATE TABLE managed_runs (id BLOB, workstream_id BLOB, agent_kind TEXT, lease_owner TEXT,
 state TEXT, lease_expires_at INTEGER, started_at INTEGER, native_session_id TEXT, scope_by_id INTEGER);
"""


class ProjectSelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repository = WorkstreamRepository(self.root / "memory.sqlite")
        self.scope = ProjectScope("default", "widget", self.root)
        self.first, self.second = str(uuid.uuid4()), str(uuid.uuid4())
        self.choices = [replace(self.scope, project_id=self.first),
                        replace(self.scope, project="acme-widget", project_id=self.second)]
        with sqlite3.connect(self.repository.database_path) as connection:
            connection.executescript(SCHEMA)
            connection.execute("INSERT INTO workspaces VALUES (?, 'default')", (b"w",))
            for choice in self.choices:
                connection.execute("INSERT INTO projects (id, workspace_id, name, legacy_name) VALUES (?, ?, ?, ?)",
                                   (uuid.UUID(choice.project_id).bytes, b"w", choice.project, "widget"))
                connection.execute("INSERT INTO workstreams VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                   (uuid.uuid4().bytes, b"w", uuid.UUID(choice.project_id).bytes,
                                    "repo", "tree", "shared", str(self.root), 1, 1))
        self.api = Mock(endpoint="http://memory.test")
        self.api.project_candidates.return_value = (self.choices, False)
        self.api.list_workstreams.return_value = []
        self.choose = Mock(return_value=self.choices[0])

    def resolve(self, scope=None, **options):
        return resolve_project_scope(scope or self.scope, self.repository, self.root,
                                     api=self.api, chooser=self.choose, **options)

    def test_collision_requires_explicit_choice_then_reuses_authorized_id(self):
        selected = self.resolve()
        self.assertEqual(selected.project_id, self.first)
        self.assertEqual([row.project_id for row in self.repository.list_for(selected)], [self.first])
        self.assertEqual(self.resolve(), selected)
        self.choose.assert_called_once()
        self.assertEqual(self.api.list_workstreams.call_count, 2)
        self.assertEqual([row.project_id for row in self.repository.list_for(
            replace(self.scope, project_id=self.second))], [self.second])

    def test_cancel_or_server_refusal_never_persists_a_choice(self):
        self.choose.return_value = None
        with self.assertRaises(ProjectSelectionCancelled):
            self.resolve()
        self.assertFalse((self.root / "projects.json").exists())
        self.api.list_workstreams.assert_not_called()
        self.choose.return_value = self.choices[0]
        self.api.list_workstreams.side_effect = PluginError("permission revoked")
        with self.assertRaisesRegex(PluginError, "permission revoked"):
            self.resolve()
        self.assertFalse((self.root / "projects.json").exists())

    def test_unattended_restore_defers_until_an_explicit_choice_is_saved(self):
        with self.assertRaises(ProjectSelectionRequired):
            self.resolve(interactive=False)
        self.api.project_candidates.assert_not_called()
        selected = self.resolve()
        self.assertEqual(self.resolve(interactive=False), selected)
        self.choose.assert_called_once()

    def test_binding_isolated_by_server_checkout_workspace_name_and_remotes(self):
        self.resolve()
        other = self.root / "linked"
        other.mkdir()
        variants = [replace(self.scope, checkout_root=other), replace(self.scope, project="acme-widget")]
        # Both labels collide, and a linked checkout must obtain its own choice.
        with sqlite3.connect(self.repository.database_path) as connection:
            connection.execute("UPDATE projects SET legacy_name='acme-widget' WHERE name='widget'")
        for scope in variants:
            with self.subTest(scope=scope), self.assertRaises(ProjectSelectionRequired):
                self.resolve(scope, interactive=False)
        self.api.endpoint = "http://other.test"
        with self.assertRaises(ProjectSelectionRequired):
            self.resolve(interactive=False)
        self.api.endpoint = "http://memory.test"
        with patch("herdr_ai_memory.projects.subprocess.run", return_value=subprocess.CompletedProcess(
            [], 0, "changed-repository-identity", "")):
            with self.assertRaises(ProjectSelectionRequired):
                self.resolve(interactive=False)

    def test_unknown_or_foreign_workspace_id_is_refused_locally(self):
        for scope in (replace(self.scope, project_id=str(uuid.uuid4())),
                      replace(self.scope, project_id=self.first, workspace="foreign")):
            with self.subTest(scope=scope), self.assertRaisesRegex(PluginError, "expected one project"):
                self.resolve(scope)
        self.api.list_workstreams.assert_not_called()

    def test_cached_revocation_keeps_binding_and_does_not_choose_another_project(self):
        self.resolve()
        before = (self.root / "projects.json").read_text()
        self.api.list_workstreams.side_effect = PluginError("permission revoked")
        with self.assertRaisesRegex(PluginError, "permission revoked"):
            self.resolve()
        self.choose.assert_called_once()
        self.assertEqual((self.root / "projects.json").read_text(), before)

    def test_cold_restore_with_collision_defers_then_uses_saved_uuid(self):
        session = HerdrSession("test", str(self.root / "herdr.sock"))
        registry = LaunchRegistry(self.root / "launches.json", session)
        record = LaunchRecord("shared", "codex", "w1", "w1:p3", str(self.root),
                              "default", "widget", "w1:p1", session.socket_path)
        registry.save(record)
        herdr = Mock()
        herdr.list_panes.return_value = [{"pane_id": pane, "cwd": str(self.root)}
                                        for pane in ("w1:p3", "w1:p1")]
        herdr.process_info.return_value = {"shell_pid": 1, "foreground_process_group_id": 1,
                                           "foreground_processes": [{"pid": 1}]}
        restore = StartupRestorer(herdr, self.repository, self.api, Mock(), registry)
        self.assertEqual(restore.restore_all(), [])
        herdr.run.assert_not_called()
        self.resolve()
        self.assertEqual(restore.restore_all(), [])
        command = herdr.run.call_args_list[0].args[1]
        self.assertIn(f"--project-id={self.first}", command)
        self.assertNotIn("--project widget", command)
        self.assertEqual(registry.find(self.root, "shared", self.first).ai_memory_project_id, self.first)

    def test_restore_refuses_a_pane_that_becomes_busy_during_authorization(self):
        self.resolve()
        session = HerdrSession("test", str(self.root / "herdr.sock"))
        registry = LaunchRegistry(self.root / "launches.json", session)
        record = LaunchRecord("shared", "codex", "w1", "w1:p3", str(self.root),
                              "default", "widget", "w1:p1", session.socket_path)
        registry.save(record)
        herdr = Mock()
        herdr.list_panes.return_value = [{"pane_id": pane, "cwd": str(self.root)}
                                        for pane in ("w1:p3", "w1:p1")]
        idle = {"shell_pid": 1, "foreground_process_group_id": 1, "foreground_processes": [{"pid": 1}]}
        snapshots = iter([idle, {**idle, "foreground_process_group_id": 2}])
        busy = {**idle, "foreground_process_group_id": 2}
        herdr.process_info.side_effect = lambda _: next(snapshots, busy)
        with patch('herdr_ai_memory.pane_readiness.time.sleep'):
            failures = StartupRestorer(herdr, self.repository, self.api, Mock(), registry).restore_all()
        self.assertEqual(len(failures), 1)
        herdr.run.assert_not_called()
        self.assertEqual(registry.all(), [record])

    def test_project_picker_uses_authorized_labels_and_cancels_without_default(self):
        runner = Mock(return_value=subprocess.CompletedProcess([], 130, "", ""))
        self.assertIsNone(choose_project(self.choices, True, runner))
        self.assertIn("More matches exist", runner.call_args.args[0][-1])
        runner.return_value = subprocess.CompletedProcess([], 0, f"acme-widget  [{self.second}]\n", "")
        self.assertEqual(choose_project(self.choices, False, runner), self.choices[1])

    def test_terminal_reconnect_resolves_a_deferred_collision_in_existing_panes(self):
        (self.root / "config.toml").write_text(f'database_path = "{self.repository.database_path}"\n')
        session = HerdrSession("test", str(self.root / "herdr.sock"))
        registry = LaunchRegistry(self.root / "launches.json", session)
        registry.save(LaunchRecord("shared", "codex", "w1", "w1:p3", str(self.root),
                                   "default", "widget", "w1:p1", session.socket_path))
        herdr = Mock()
        herdr.list_panes.return_value = [{"pane_id": pane, "cwd": str(self.root)}
                                        for pane in ("w1:p3", "w1:p1")]
        herdr.process_info.return_value = {"shell_pid": 1, "foreground_process_group_id": 1,
                                           "foreground_processes": [{"pid": 1}]}
        with patch("herdr_ai_memory.bootstrap.AiMemoryRunClient", return_value=self.api), \
             patch("herdr_ai_memory.projects.choose_project", self.choose):
            _prepare_workspace(herdr, self.root, registry, None, {}, Mock())
        self.assertEqual(registry.find(self.root, "shared", self.first).ai_memory_project_id, self.first)
        self.assertIn(f"--project-id={self.first}", herdr.run.call_args_list[0].args[1])
        herdr.list_all_panes.assert_not_called()
        herdr.focus_workspace.assert_called_once_with("w1")

    def test_selection_with_no_recorded_workstream_preserves_launch_and_starts_nothing(self):
        with sqlite3.connect(self.repository.database_path) as connection:
            connection.execute("DELETE FROM workstreams WHERE project_id=?", (uuid.UUID(self.second).bytes,))
        self.choose.return_value = self.choices[1]
        self.resolve()
        session = HerdrSession("test", str(self.root / "herdr.sock"))
        registry = LaunchRegistry(self.root / "launches.json", session)
        record = LaunchRecord("shared", "codex", "w1", "w1:p3", str(self.root),
                              "default", "widget", "w1:p1", session.socket_path)
        registry.save(record)
        herdr = Mock()
        herdr.list_panes.return_value = [{"pane_id": pane, "cwd": str(self.root)}
                                        for pane in ("w1:p3", "w1:p1")]
        herdr.process_info.return_value = {"shell_pid": 1, "foreground_process_group_id": 1,
                                           "foreground_processes": [{"pid": 1}]}
        failures = StartupRestorer(herdr, self.repository, self.api, Mock(), registry).restore_all()
        self.assertEqual(len(failures), 1)
        herdr.run.assert_not_called()
        self.assertEqual(registry.all(), [record])

    def test_corrupt_binding_is_preserved_and_refused(self):
        path = self.root / "projects.json"
        path.write_text("broken")
        with self.assertRaisesRegex(PluginError, "expected readable JSON"):
            self.resolve()
        self.assertEqual(path.read_text(), "broken")
