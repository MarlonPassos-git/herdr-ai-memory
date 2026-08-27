"""Context-aware graceful close for plugin-managed Herdr workspaces."""

import os
from pathlib import Path
import shutil
import sys

from .ai_memory_api import AiMemoryRunClient
from .commands import HerdrClient
from .config import load_config, plugin_config_dir
from .database import WorkstreamRepository
from .errors import PluginError
from .lifecycle import RunTerminator
from .processes import ProcfsInspector
from .registry import LaunchRecord, LaunchRegistry
from .scope import resolve_scope


def close_active_workspace(environment: dict[str, str] | None = None) -> int:
    """Sync a plugin-owned run, then close its workspace.

    Usage example: ``close_active_workspace(dict(os.environ))``.
    """
    try:
        _close_workspace(dict(os.environ) if environment is None else dict(environment))
        return 0
    except (PluginError, OSError) as error:
        print(f"herdr-ai-memory: workspace mantido aberto: {error}", file=sys.stderr)
        if sys.stdin.isatty():
            input("Pressione Enter para fechar este aviso…")
        return 1


def _close_workspace(environment: dict[str, str]) -> None:
    workspace_id, pane_cwd, herdr = _close_context(environment)
    config_dir = plugin_config_dir(herdr)
    config = load_config(config_dir / "config.toml")
    repository = WorkstreamRepository(config.database_path)
    registry = LaunchRegistry(config_dir / "launches.json")
    scope = resolve_scope(pane_cwd)
    checkout = scope.checkout_root
    record = _current_launch(registry, workspace_id, checkout)
    if record is not None:
        workstreams = repository.list_for(scope)
        _terminate_record(record, workstreams, checkout, workspace_id, herdr,
                          registry, config.database_path)
    HerdrClient(herdr).close_workspace(workspace_id)


def _close_context(environment: dict[str, str]) -> tuple[str, Path, str]:
    workspace_id = environment.get("HERDR_ACTIVE_WORKSPACE_ID", "")
    raw_cwd = environment.get("HERDR_ACTIVE_PANE_CWD", "")
    if not workspace_id or not raw_cwd:
        found = (workspace_id, raw_cwd)
        raise PluginError(f"active workspace context {found!r}: expected workspace ID and pane CWD")
    herdr = environment.get("HERDR_BIN_PATH") or shutil.which("herdr") or "herdr"
    return workspace_id, Path(raw_cwd).resolve(strict=True), herdr


def _current_launch(registry: LaunchRegistry, workspace_id: str,
                    checkout: Path) -> LaunchRecord | None:
    records = [record for record in registry.for_workspace(workspace_id)
               if Path(record.checkout_root) == checkout]
    if len(records) > 1:
        names = sorted(record.workstream_name for record in records)
        raise PluginError(f"workspace launches {names!r}: expected at most one current checkout run")
    return records[0] if records else None


def _terminate_record(record: LaunchRecord, workstreams, checkout: Path,
                      workspace_id: str, herdr: str, registry: LaunchRegistry,
                      database_path: Path) -> None:
    selected = next((row for row in workstreams if row.name == record.workstream_name), None)
    if selected is None or not selected.active:
        return
    terminator = RunTerminator(HerdrClient(herdr), ProcfsInspector(),
                               AiMemoryRunClient(database_path=database_path), registry)
    terminator.terminate(selected, checkout, workspace_id)
