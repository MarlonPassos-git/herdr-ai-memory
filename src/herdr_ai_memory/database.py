"""Read AI Memory workstreams through a fail-closed SQLite adapter."""

from pathlib import Path
import sqlite3
import time
import uuid

from .agents import harness_name
from .errors import PluginError
from .models import ActiveRunIdentity, ProjectScope, Workstream
from .selector import NAME_PATTERN

EXPECTED_COLUMNS = {
    "workspaces": {"id", "name"},
    "projects": {"id", "workspace_id", "name"},
    "workstreams": {
        "id", "workspace_id", "project_id", "repo_fingerprint", "worktree_fingerprint",
        "name", "cwd", "selected_at", "updated_at",
    },
    "workstream_native_sessions": {"workstream_id", "agent_kind", "is_current", "updated_at"},
    "managed_runs": {"id", "workstream_id", "agent_kind", "lease_owner", "state", "lease_expires_at", "started_at"},
}


class WorkstreamRepository:
    """Query AI Memory workstreams, including optional project coordinate keys.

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
        rows = self._query(_WORKSTREAM_QUERY, scope)
        return self._map_current_checkout(rows, scope.checkout_root)

    def list_for_roots(self, scope: ProjectScope, checkout_roots: tuple[Path, ...]) -> list[Workstream]:
        """Return project rows from linked checkouts; example: ``repository.list_for_roots(scope, roots)``."""
        rows = self._query(_WORKSTREAM_QUERY, scope)
        workstreams = [self._map_current_checkout(rows, root) for root in checkout_roots]
        return sorted((item for group in workstreams for item in group),
                      key=lambda item: item.last_activity, reverse=True)

    def active_for_checkout(self, checkout_root: Path) -> list[Workstream]:
        """Return active runs across workspaces; example: ``repository.active_for_checkout(root)``."""
        rows = self._query(_ACTIVE_CHECKOUT_QUERY)
        matches = self._map_current_checkout(rows, checkout_root)
        return [workstream for workstream in matches if workstream.active]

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

    def _query(self, query: str, scope: ProjectScope | None = None) -> list[tuple]:
        try:
            with self._connect() as connection:
                self._validate_schema(connection)
                parameters = ()
                if scope is not None:
                    project_id = _resolve_project_id(connection, scope)
                    if project_id is None:
                        return []
                    parameters = (scope.workspace, project_id)
                run_columns = _table_columns(connection, "managed_runs")
                native_session = ("mr.native_session_id" if "native_session_id" in run_columns
                                  else "NULL")
                scope_by_id = "mr.scope_by_id" if "scope_by_id" in run_columns else "0"
                codex_session = _CODEX_SESSION if "native_session_id" in _table_columns(
                    connection, "workstream_native_sessions",
                ) else "NULL"
                return connection.execute(
                    query.format(native_session=native_session, scope_by_id=scope_by_id,
                                 codex_session=codex_session), parameters,
                ).fetchall()
        except sqlite3.Error as error:
            message = f"database {self.database_path}: expected readable AI Memory SQLite: {error}"
            raise PluginError(message) from error

    def _validate_schema(self, connection: sqlite3.Connection) -> None:
        for table, expected in EXPECTED_COLUMNS.items():
            actual = _table_columns(connection, table)
            if not expected.issubset(actual):
                missing = sorted(expected - actual)
                raise PluginError(
                    f"schema {table} missing {missing!r}: expected compatible AI Memory managed-workstream columns",
                )

    def _map_current_checkout(self, rows: list[tuple], root: Path) -> list[Workstream]:
        matches: list[Workstream] = []
        now_micros = self.clock() // 1_000
        for row in rows:
            (name, workspace_name, project_name, cwd, selected_at, updated_at,
             native_agent, project_id, codex_session, *run_values) = row
            if _saved_checkout_root(Path(cwd)) != root:
                continue
            if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
                raise PluginError(f"invalid workstream name {name!r}: expected ^[a-z0-9][a-z0-9._-]{{0,63}}$")
            _validate_persisted_label("workstream name", name)
            _validate_persisted_label("workspace name", workspace_name)
            _validate_persisted_label("project name", project_name)
            project_id = _uuid_text(project_id, "project id")
            active_run = _map_active_run(run_values, Path(cwd), now_micros, project_id)
            agent = active_run.agent if active_run else native_agent
            if agent is not None:
                _validate_persisted_label("agent kind", agent)
                agent = harness_name(agent)
            matches.append(Workstream(name, agent, max(selected_at, updated_at),
                                      active_run is not None, active_run, workspace_name, root,
                                      project_name, project_id, codex_session))
        return matches


def _map_active_run(values: list[object], cwd: Path, now_micros: int,
                    project_id: str) -> ActiveRunIdentity | None:
    run_id, workstream_id, agent, owner, state, lease, native_session, repo, worktree, scope_by_id = values
    if state != "active" or not isinstance(lease, int) or lease <= now_micros:
        return None
    if scope_by_id not in (0, 1):
        raise PluginError(f"run scope_by_id {scope_by_id!r}: expected 0 or 1")
    labels = (("run agent", agent), ("lease owner", owner),
              ("repository fingerprint", repo), ("worktree fingerprint", worktree))
    for field, value in labels:
        _validate_persisted_label(field, value)
    if native_session is not None:
        _validate_persisted_label("native session id", native_session)
    return ActiveRunIdentity(
        _uuid_text(run_id, "managed run id"), _uuid_text(workstream_id, "workstream id"),
        harness_name(str(agent)), str(owner), cwd, str(repo), str(worktree),
        str(native_session) if native_session is not None else None,
        project_id, bool(scope_by_id),
    )


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _resolve_project_id(connection: sqlite3.Connection, scope: ProjectScope) -> bytes | str | None:
    if scope.project_id is not None:
        project_id = _uuid_text(scope.project_id, "project id")
        rows = connection.execute(
            "SELECT p.id FROM projects p JOIN workspaces w ON w.id = p.workspace_id "
            "WHERE w.name = ? AND (p.id = ? OR p.id = ?)",
            (scope.workspace, uuid.UUID(project_id).bytes, project_id),
        ).fetchall()
        if len(rows) != 1:
            raise PluginError(f"project id {project_id!r}: expected one project in workspace {scope.workspace!r}")
        return rows[0][0]
    columns = _table_columns(connection, "projects")
    matches = ["p.name = :project"]
    # AI Memory V76 stores derived names after repository identity resolution
    # (#1033). Older supported schemas only have the current project name.
    for column in ("canonical_name", "legacy_name"):
        if column in columns:
            matches.append(f"(p.{column} = :project AND p.{column} <> '')")
    query = f"""
        SELECT p.id FROM projects p JOIN workspaces w ON w.id = p.workspace_id
        WHERE w.name = :workspace AND ({' OR '.join(matches)})
        LIMIT 2
    """
    projects = connection.execute(query, {"workspace": scope.workspace, "project": scope.project}).fetchall()
    if len(projects) > 1:
        raise AmbiguousProjectError(
            f"project {scope.project!r} in workspace {scope.workspace!r}: "
            "expected exactly one project matching the current, canonical, or legacy name",
        )
    return projects[0][0] if projects else None


class AmbiguousProjectError(PluginError):
    """Require an explicit authorized project selection instead of guessing."""


def _uuid_text(value: object, field: str) -> str:
    try:
        raw = bytes(value) if isinstance(value, (bytes, bytearray, memoryview)) else str(value)
        return str(uuid.UUID(bytes=raw) if isinstance(raw, bytes) else uuid.UUID(raw))
    except (TypeError, ValueError, AttributeError) as error:
        raise PluginError(f"invalid {field} {value!r}: expected UUID bytes or text") from error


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


_CODEX_SESSION = """(SELECT ns.native_session_id FROM workstream_native_sessions ns
    WHERE ns.workstream_id = ws.id AND ns.agent_kind = 'codex' AND ns.is_current = 1)"""

_WORKSTREAM_SELECT = """
SELECT ws.name, w.name, p.name, ws.cwd, ws.selected_at, ws.updated_at,
       (SELECT ns.agent_kind FROM workstream_native_sessions ns
        WHERE ns.workstream_id = ws.id AND ns.is_current = 1
        ORDER BY ns.updated_at DESC LIMIT 1) AS latest_agent, p.id, {codex_session},
       mr.id, mr.workstream_id, mr.agent_kind, mr.lease_owner, mr.state,
       mr.lease_expires_at, {native_session}, ws.repo_fingerprint, ws.worktree_fingerprint, {scope_by_id}
FROM workstreams ws
JOIN workspaces w ON w.id = ws.workspace_id
JOIN projects p ON p.id = ws.project_id
LEFT JOIN managed_runs mr ON mr.id = (
    SELECT candidate.id FROM managed_runs candidate
    WHERE candidate.workstream_id = ws.id AND candidate.state = 'active'
    ORDER BY candidate.started_at DESC LIMIT 1
)
"""

_WORKSTREAM_QUERY = _WORKSTREAM_SELECT + """
WHERE w.name = ? AND p.id = ?
ORDER BY ws.selected_at DESC
"""

_ACTIVE_CHECKOUT_QUERY = _WORKSTREAM_SELECT + """
WHERE mr.id IS NOT NULL
ORDER BY ws.selected_at DESC
"""
