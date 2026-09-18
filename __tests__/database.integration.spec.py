from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid

from herdr_ai_memory.database import WorkstreamRepository
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import ProjectScope


SCHEMA = """
CREATE TABLE workspaces (id BLOB, name TEXT);
CREATE TABLE projects (id BLOB, workspace_id BLOB, name TEXT);
CREATE TABLE workstreams (id BLOB, workspace_id BLOB, project_id BLOB, repo_fingerprint TEXT,
                          worktree_fingerprint TEXT, name TEXT, cwd TEXT, selected_at INTEGER,
                          updated_at INTEGER);
CREATE TABLE workstream_native_sessions (workstream_id BLOB, agent_kind TEXT, is_current INTEGER,
                                         updated_at INTEGER);
CREATE TABLE managed_runs (id BLOB, workstream_id BLOB, agent_kind TEXT, lease_owner TEXT,
                           state TEXT, lease_expires_at INTEGER, started_at INTEGER);
"""


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.database_path = self.root / "memory.sqlite"
        self.connection = sqlite3.connect(self.database_path)
        self.connection.executescript(SCHEMA)
        self.connection.execute("INSERT INTO workspaces VALUES (?, ?)", (b"w", "default"))
        self.connection.execute("INSERT INTO projects VALUES (?, ?, ?)", (b"p", b"w", "project"))

    def tearDown(self):
        """Close fixture database before removing temporary tree."""
        self.connection.close()
        self.temporary.cleanup()

    def insert_workstream(self, identifier, name, cwd, selected, agent=None, run=None):
        self.connection.execute(
            "INSERT INTO workstreams VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (identifier, b"w", b"p", "repo", "worktree", name, str(cwd), selected, selected),
        )
        if agent:
            self.connection.execute("INSERT INTO workstream_native_sessions VALUES (?, ?, 1, ?)", (identifier, agent, selected))
        if run:
            run_id = uuid.uuid5(uuid.NAMESPACE_OID, name).bytes
            self.connection.execute(
                "INSERT INTO managed_runs VALUES (?, ?, ?, ?, ?, ?, ?)",
                (run_id, identifier, run[0], run[1], *run[2:]),
            )
        self.connection.commit()

    def test_orders_rows_filters_checkout_and_computes_lease_state(self):
        other = self.root / "other"
        other.mkdir()
        now = 2_000_000
        older_id = uuid.uuid4().bytes
        newer_id = uuid.uuid4().bytes
        self.insert_workstream(older_id, "older", self.root, 10, "claude", ("codex", "host:7", "active", now + 1, 1))
        self.insert_workstream(newer_id, "newer", self.root, 20, "codex", ("claude", "host:8", "active", now - 1, 2))
        self.insert_workstream(b"3", "hidden", other, 30)
        scope = ProjectScope("default", "project", self.root.resolve())
        rows = WorkstreamRepository(self.database_path, clock=lambda: now * 1_000).list_for(scope)
        self.assertEqual([row.name for row in rows], ["newer", "older"])
        self.assertEqual([row.active for row in rows], [False, True])
        self.assertEqual(rows[0].latest_agent, "codex")
        self.assertEqual(rows[1].latest_agent, "codex")
        self.assertEqual(rows[1].active_run.lease_owner, "host:7")

    def test_database_remains_query_only_and_rejects_invalid_run_identity(self):
        identifier = uuid.uuid4().bytes
        now = 2_000_000
        self.insert_workstream(identifier, "feature", self.root, 10, run=("codex", "host:7", "active", now + 1, 1))
        repository = WorkstreamRepository(self.database_path, clock=lambda: now * 1_000)
        with repository._connect() as connection:
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                connection.execute("UPDATE workstreams SET name = 'changed'")
        self.connection.execute("UPDATE managed_runs SET id = ?", (b"bad",))
        self.connection.commit()
        scope = ProjectScope("default", "project", self.root.resolve())
        with self.assertRaisesRegex(PluginError, "expected UUID"):
            repository.list_for(scope)

    def test_v2_native_session_identity_is_available_for_orphan_finalization(self):
        identifier = uuid.uuid4().bytes
        now = 2_000_000
        self.insert_workstream(identifier, "feature", self.root, 10,
                               run=("codex", "host:7", "active", now + 1, 1))
        self.connection.execute("ALTER TABLE managed_runs ADD COLUMN native_session_id TEXT")
        native_session = str(uuid.uuid4())
        self.connection.execute("UPDATE managed_runs SET native_session_id = ?", (native_session,))
        self.connection.commit()
        scope = ProjectScope("default", "project", self.root.resolve())
        rows = WorkstreamRepository(self.database_path, clock=lambda: now * 1_000).list_for(scope)
        self.assertEqual(rows[0].active_run.native_session_id, native_session)

    def test_ai_memory_agent_kinds_are_normalized_to_plugin_harnesses(self):
        now = 2_000_000
        self.insert_workstream(uuid.uuid4().bytes, "opencode-run", self.root, 10,
                               agent="open-code", run=("open-code", "host:9", "active", now + 1, 1))
        self.insert_workstream(uuid.uuid4().bytes, "claude-run", self.root, 20,
                               agent="claude-code", run=("claude-code", "host:10", "active", now + 1, 1))
        scope = ProjectScope("default", "project", self.root.resolve())
        rows = WorkstreamRepository(self.database_path, clock=lambda: now * 1_000).list_for(scope)
        by_name = {row.name: row for row in rows}
        self.assertEqual(by_name["opencode-run"].latest_agent, "opencode")
        self.assertEqual(by_name["opencode-run"].active_run.agent, "opencode")
        self.assertEqual(by_name["claude-run"].latest_agent, "claude")
        self.assertEqual(by_name["claude-run"].active_run.agent, "claude")

    def test_duplicate_check_is_limited_to_current_checkout(self):
        self.insert_workstream(b"1", "feature", self.root, 10)
        scope = ProjectScope("default", "project", self.root.resolve())
        repository = WorkstreamRepository(self.database_path)
        self.assertTrue(repository.name_exists(scope, "feature"))
        self.assertFalse(repository.name_exists(scope, "different"))

    def test_linked_checkout_rows_remain_visible_from_project_scope(self):
        linked = self.root / "aaa"
        linked.mkdir()
        self.insert_workstream(b"1", "aaa", linked, 10)
        scope = ProjectScope("default", "project", self.root.resolve())
        rows = WorkstreamRepository(self.database_path).list_for_roots(
            scope, (self.root.resolve(), linked.resolve()),
        )
        self.assertEqual((rows[0].name, rows[0].checkout_root), ("aaa", linked.resolve()))

    def test_active_checkout_lookup_crosses_ai_memory_workspaces(self):
        workspace_id, project_id = b"other-w", b"other-p"
        identifier = uuid.uuid4().bytes
        now = 2_000_000
        self.connection.execute("INSERT INTO workspaces VALUES (?, ?)", (workspace_id, "eengs-6426"))
        self.connection.execute("INSERT INTO projects VALUES (?, ?, ?)",
                                (project_id, workspace_id, "project"))
        self.connection.execute(
            "INSERT INTO workstreams VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (identifier, workspace_id, project_id, "repo", "tree", "default",
             str(self.root), 10, 10),
        )
        run_id = uuid.uuid4().bytes
        self.connection.execute("INSERT INTO managed_runs VALUES (?, ?, ?, ?, ?, ?, ?)",
                                (run_id, identifier, "codex", "host:13", "active", now + 1, 1))
        self.connection.commit()
        rows = WorkstreamRepository(self.database_path, clock=lambda: now * 1_000).active_for_checkout(
            self.root.resolve())
        self.assertEqual([(row.workspace_name, row.name) for row in rows], [("eengs-6426", "default")])

    def test_missing_database_and_incompatible_schema_fail_explicitly(self):
        scope = ProjectScope("default", "project", self.root.resolve())
        with self.assertRaisesRegex(PluginError, "expected existing SQLite file"):
            WorkstreamRepository(self.root / "missing.sqlite").list_for(scope)
        broken = self.root / "broken.sqlite"
        sqlite3.connect(broken).close()
        with self.assertRaisesRegex(PluginError, "expected compatible AI Memory managed-workstream columns"):
            WorkstreamRepository(broken).list_for(scope)

    def test_corrupt_sqlite_and_control_characters_fail_closed(self):
        corrupt = self.root / "corrupt.sqlite"
        corrupt.write_bytes(b"not sqlite")
        scope = ProjectScope("default", "project", self.root.resolve())
        with self.assertRaisesRegex(PluginError, "expected readable AI Memory SQLite"):
            WorkstreamRepository(corrupt).list_for(scope)
        self.insert_workstream(b"bad", "bad\x1bname", self.root, 10)
        with self.assertRaisesRegex(PluginError, r"expected \^\[a-z0-9\]"):
            WorkstreamRepository(self.database_path).list_for(scope)
