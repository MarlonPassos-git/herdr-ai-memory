"""Context-aware graceful close for plugin-managed Herdr workspaces."""

import os
from pathlib import Path
import shutil
import sys

from .ai_memory_api import AiMemoryRunClient
from .commands import HerdrClient
from .config import load_config, plugin_config_dir
from .database import WorkstreamRepository
from .diagnostics import record_failure
from .errors import PluginError
from .lifecycle import RunTerminator
from .processes import ProcfsInspector
from .registry import LaunchRecord, LaunchRegistry
from .projects import record_scope
from .scope import resolve_scope
from .locking import file_lock
from .sessions import checkout_lock_path, session_context


def close_active_workspace(environment: dict[str, str] | None = None) -> int:
    """Sync a plugin-owned run, then close its workspace.

    Usage example: ``close_active_workspace(dict(os.environ))``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    diagnostic_context: dict[str, str] = {}
    try:
        _close_workspace(env, diagnostic_context)
        return 0
    except (PluginError, OSError) as error:
        record_failure(env, "close_workspace", error, **diagnostic_context)
        print(f"herdr-ai-memory: workspace kept open: {error}", file=sys.stderr)
        if sys.stdin.isatty():
            input("Press Enter to dismiss this notice…")
        return 1


def _close_workspace(environment: dict[str, str], diagnostic_context: dict[str, str]) -> None:
    workspace_id, pane_cwd, herdr = _close_context(environment)
    config_dir = plugin_config_dir(herdr)
    config = load_config(config_dir / "config.toml")
    repository = WorkstreamRepository(config.database_path)
    session = session_context(herdr, environment)
    registry = LaunchRegistry(config_dir / "launches.json", session)
    scope = resolve_scope(pane_cwd)
    checkout = scope.checkout_root
    with file_lock(checkout_lock_path(config_dir, checkout)):
        record = _current_launch(registry, workspace_id, checkout)
        if record is not None:
            diagnostic_context.update(pane_id=record.pane_id, workstream=record.workstream_name)
            if record.ai_memory_workspace and record.ai_memory_project:
                recorded_scope = record_scope(record, checkout)
                workstreams = repository.list_for(recorded_scope)
            else:
                workstreams = repository.list_for(scope)
            _terminate_record(record, workstreams, checkout, workspace_id, herdr,
                              registry, config.database_path)
        HerdrClient(herdr, session=session).close_workspace(workspace_id)


def _close_context(environment: dict[str, str]) -> tuple[str, Path, str]:
    workspace_id = environment.get("HERDR_ACTIVE_WORKSPACE_ID", "")
    raw_cwd = environment.get("HERDR_ACTIVE_PANE_CWD", "")
    if not workspace_id or not raw_cwd:
        found = (workspace_id, raw_cwd)
        raise PluginError(f"active workspace context {found!r}: expected workspace ID and pane CWD",
                          code="invalid_workspace_context")
    herdr = environment.get("HERDR_BIN_PATH") or shutil.which("herdr") or "herdr"
    return workspace_id, Path(raw_cwd).resolve(strict=True), herdr


def _current_launch(registry: LaunchRegistry, workspace_id: str,
                    checkout: Path) -> LaunchRecord | None:
    records = [record for record in registry.for_workspace(workspace_id)
               if Path(record.checkout_root) == checkout]
    if len(records) > 1:
        names = sorted(record.workstream_name for record in records)
        raise PluginError(f"workspace launches {names!r}: expected at most one current checkout run",
                          code="ambiguous_workspace_launch")
    return records[0] if records else None


def _terminate_record(record: LaunchRecord, workstreams, checkout: Path,
                      workspace_id: str, herdr: str, registry: LaunchRegistry,
                      database_path: Path) -> None:
    matches = [row for row in workstreams if row.name == record.workstream_name
               and (not record.ai_memory_workspace or row.workspace_name == record.ai_memory_workspace)]
    if len(matches) > 1:
        raise PluginError(f"workstream {record.workstream_name!r}: expected one identity before workspace close",
                          code="ambiguous_workstream")
    selected = matches[0] if matches else None
    if selected is None or not selected.active:
        if registry.session and record.herdr_session != registry.session_id:
            raise PluginError("legacy launch: expected certified session before workspace close",
                              code="unverified_herdr_session")
        return
    terminator = RunTerminator(HerdrClient(herdr, session=registry.session), ProcfsInspector(),
                               AiMemoryRunClient(database_path=database_path), registry)
    terminator.terminate(selected, checkout, workspace_id)
