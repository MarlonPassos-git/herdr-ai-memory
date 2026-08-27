from pathlib import Path
import sqlite3
import tempfile
import unittest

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
CREATE TABLE managed_runs (workstream_id BLOB, state TEXT, lease_expires_at INTEGER, started_at INTEGER);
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
            self.connection.execute("INSERT INTO managed_runs VALUES (?, ?, ?, ?)", (identifier, *run))
        self.connection.commit()

    def test_orders_rows_filters_checkout_and_computes_lease_state(self):
        other = self.root / "other"
        other.mkdir()
        now = 2_000_000
        self.insert_workstream(b"1", "older", self.root, 10, "claude", ("active", now + 1, 1))
        self.insert_workstream(b"2", "newer", self.root, 20, "codex", ("active", now - 1, 2))
        self.insert_workstream(b"3", "hidden", other, 30)
        scope = ProjectScope("default", "project", self.root.resolve())
        rows = WorkstreamRepository(self.database_path, clock=lambda: now * 1_000).list_for(scope)
        self.assertEqual([row.name for row in rows], ["newer", "older"])
        self.assertEqual([row.active for row in rows], [False, True])
        self.assertEqual(rows[0].latest_agent, "codex")

    def test_duplicate_check_is_limited_to_current_checkout(self):
        self.insert_workstream(b"1", "feature", self.root, 10)
        scope = ProjectScope("default", "project", self.root.resolve())
        repository = WorkstreamRepository(self.database_path)
        self.assertTrue(repository.name_exists(scope, "feature"))
        self.assertFalse(repository.name_exists(scope, "different"))

    def test_missing_database_and_incompatible_schema_fail_explicitly(self):
        scope = ProjectScope("default", "project", self.root.resolve())
        with self.assertRaisesRegex(PluginError, "expected existing SQLite file"):
            WorkstreamRepository(self.root / "missing.sqlite").list_for(scope)
        broken = self.root / "broken.sqlite"
        sqlite3.connect(broken).close()
        with self.assertRaisesRegex(PluginError, "expected AI Memory 1.32.2 columns"):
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
