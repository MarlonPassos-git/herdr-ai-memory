"""Read AI Memory workstreams through a fail-closed SQLite adapter."""

from pathlib import Path
import sqlite3
import time

from .errors import PluginError
from .models import ProjectScope, Workstream
from .selector import NAME_PATTERN

EXPECTED_COLUMNS = {
    "workspaces": {"id", "name"},
    "projects": {"id", "workspace_id", "name"},
    "workstreams": {"id", "workspace_id", "project_id", "repo_fingerprint", "worktree_fingerprint", "name", "cwd", "selected_at", "updated_at"},
    "workstream_native_sessions": {"workstream_id", "agent_kind", "is_current", "updated_at"},
    "managed_runs": {"workstream_id", "state", "lease_expires_at", "started_at"},
}


class WorkstreamRepository:
    """Query known AI Memory 1.32.2 schema read-only.

    Usage example: ``WorkstreamRepository(Path("memory.sqlite")).list_for(scope)``.
    """

    def __init__(self, database_path: Path, clock=time.time_ns):
        """Inject database location and deterministic clock.

        Usage example: ``WorkstreamRepository(Path("memory.sqlite"))``.
        """
        self.database_path = database_path
        self.clock = clock

    def list_for(self, scope: ProjectScope) -> list[Workstream]:
        """Return current-checkout rows ordered by selection time.

        Usage example: ``repository.list_for(scope)``.
        """
        try:
            with self._connect() as connection:
                self._validate_schema(connection)
                rows = connection.execute(_WORKSTREAM_QUERY, (scope.workspace, scope.project)).fetchall()
        except sqlite3.Error as error:
            raise PluginError(f"database {self.database_path}: expected readable AI Memory SQLite: {error}") from error
        return self._map_current_checkout(rows, scope.checkout_root)

    def name_exists(self, scope: ProjectScope, name: str) -> bool:
        """Check duplicate name inside current checkout scope.

        Usage example: ``repository.name_exists(scope, "feature")``.
        """
        return any(workstream.name == name for workstream in self.list_for(scope))

    def _connect(self) -> sqlite3.Connection:
        if not self.database_path.is_file():
            raise PluginError(f"database {self.database_path}: expected existing SQLite file")
        uri = f"{self.database_path.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.execute("PRAGMA query_only = ON")
        if connection.execute("PRAGMA query_only").fetchone() != (1,):
            raise PluginError(f"database {self.database_path}: expected PRAGMA query_only = 1")
        return connection

    def _validate_schema(self, connection: sqlite3.Connection) -> None:
        for table, expected in EXPECTED_COLUMNS.items():
            actual = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            if not expected.issubset(actual):
                missing = sorted(expected - actual)
                raise PluginError(f"schema {table} missing {missing!r}: expected AI Memory 1.32.2 columns")

    def _map_current_checkout(self, rows: list[tuple], root: Path) -> list[Workstream]:
        matches: list[Workstream] = []
        now_micros = self.clock() // 1_000
        for name, cwd, selected_at, updated_at, agent, state, lease in rows:
            if _saved_checkout_root(Path(cwd)) != root:
                continue
            if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
                raise PluginError(f"invalid workstream name {name!r}: expected ^[a-z0-9][a-z0-9._-]{{0,63}}$")
            _validate_persisted_label("workstream name", name)
            if agent is not None:
                _validate_persisted_label("agent kind", agent)
            active = state == "active" and lease is not None and lease > now_micros
            matches.append(Workstream(name, agent, max(selected_at, updated_at), active))
        return matches


def _saved_checkout_root(saved_cwd: Path) -> Path | None:
    try:
        from .scope import resolve_checkout_root
        return resolve_checkout_root(saved_cwd.resolve(strict=True))
    except OSError:
        return None


def _validate_persisted_label(field: str, value: object) -> None:
    """Reject terminal control characters from database-owned labels."""
    if not isinstance(value, str) or not value or any(ord(character) < 32 for character in value):
        raise PluginError(f"invalid {field} {value!r}: expected non-empty text without control characters")


_WORKSTREAM_QUERY = """
SELECT ws.name, ws.cwd, ws.selected_at, ws.updated_at,
       (SELECT ns.agent_kind FROM workstream_native_sessions ns
        WHERE ns.workstream_id = ws.id AND ns.is_current = 1
        ORDER BY ns.updated_at DESC LIMIT 1) AS latest_agent,
       (SELECT mr.state FROM managed_runs mr WHERE mr.workstream_id = ws.id
        ORDER BY mr.started_at DESC LIMIT 1) AS run_state,
       (SELECT mr.lease_expires_at FROM managed_runs mr WHERE mr.workstream_id = ws.id
        ORDER BY mr.started_at DESC LIMIT 1) AS lease_expires_at
FROM workstreams ws
JOIN workspaces w ON w.id = ws.workspace_id
JOIN projects p ON p.id = ws.project_id
WHERE w.name = ? AND p.name = ?
ORDER BY ws.selected_at DESC
"""
