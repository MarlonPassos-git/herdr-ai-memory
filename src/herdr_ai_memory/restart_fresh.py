"""Restart one plugin-managed Codex run inside its current Herdr pane."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .ai_memory_api import AiMemoryRunClient
from .commands import HerdrClient, build_agent_command
from .config import load_config
from .database import WorkstreamRepository
from .errors import PluginError
from .lifecycle import RunTerminator
from .processes import ProcfsInspector
from .registry import LaunchRecord, LaunchRegistry
from .scope import resolve_scope


def open_restart_confirmation(environment: dict[str, str] | None = None) -> int:
    """Open confirmation for action context; example: ``open_restart_confirmation(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        context = _action_context(env)
        _require_enabled(env)
        _open_confirmation_popup(env, context)
        return 0
    except (PluginError, OSError) as error:
        print(f"herdr-ai-memory: restart Fresh não iniciado: {error}", file=sys.stderr)
        return 1


def confirm_restart_fresh(environment: dict[str, str] | None = None,
                          reader=input, reporter=print) -> int:
    """Confirm and restart current run; example: ``confirm_restart_fresh(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    if reader("Restart Codex Fresh? [y/N] ") not in {"y", "Y"}:
        return 0
    try:
        _restart_confirmed_run(env, reporter)
        return 0
    except (PluginError, OSError) as error:
        reporter(f"Restart Codex Fresh falhou: {error}")
        reader("Pressione Enter para fechar…")
        return 1


def _action_context(environment: dict[str, str]) -> tuple[str, str, str, str]:
    workspace_id = environment.get("HERDR_WORKSPACE_ID", "")
    tab_id = environment.get("HERDR_TAB_ID", "")
    pane_id = environment.get("HERDR_PANE_ID", "")
    cwd = _focused_cwd(environment.get("HERDR_PLUGIN_CONTEXT_JSON", ""))
    values = (workspace_id, tab_id, pane_id, cwd)
    if not all(values):
        raise PluginError(f"action context {values!r}: expected workspace, tab, pane, and cwd")
    return values


def _focused_cwd(raw_context: str) -> str:
    try:
        context = json.loads(raw_context)
    except json.JSONDecodeError as error:
        raise PluginError(f"plugin context {raw_context!r}: expected JSON object") from error
    cwd = context.get("focused_pane_cwd") or context.get("workspace_cwd")
    return cwd if isinstance(cwd, str) else ""


def _require_enabled(environment: dict[str, str]) -> None:
    config_path = Path(environment.get("HERDR_PLUGIN_CONFIG_DIR", "")) / "config.toml"
    if load_config(config_path).restart_fresh_action_enabled:
        return
    raise PluginError("restart_fresh_action.enabled false: expected true")


def _open_confirmation_popup(environment: dict[str, str], context: tuple[str, str, str, str]) -> None:
    herdr = _herdr_executable(environment)
    arguments = [herdr, "plugin", "pane", "open", "--plugin", environment["HERDR_PLUGIN_ID"],
                 "--entrypoint", "restart-fresh-confirm"]
    for name, value in zip(("WORKSPACE", "TAB", "PANE", "CWD"), context, strict=True):
        arguments.extend(["--env", f"HERDR_AI_MEMORY_SOURCE_{name}={value}"])
    result = subprocess.run(arguments, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise PluginError(f"confirmation popup {result.stderr.strip()!r}: expected successful open")


def _restart_confirmed_run(environment: dict[str, str], reporter) -> None:
    workspace_id, _, pane_id, checkout = _confirmation_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    if not config.restart_fresh_action_enabled:
        raise PluginError("restart_fresh_action.enabled false: expected true")
    registry = LaunchRegistry(config_path.parent / "launches.json")
    record = _current_pane_record(registry, workspace_id, pane_id, checkout)
    _finalize_current_run(record, checkout, config.database_path, registry,
                          _herdr_executable(environment), reporter)
    _launch_fresh(record, registry, _herdr_executable(environment))


def _confirmation_context(environment: dict[str, str]) -> tuple[str, str, str, Path]:
    workspace_id = environment.get("HERDR_AI_MEMORY_SOURCE_WORKSPACE", "")
    tab_id = environment.get("HERDR_AI_MEMORY_SOURCE_TAB", "")
    pane_id = environment.get("HERDR_AI_MEMORY_SOURCE_PANE", "")
    raw_cwd = environment.get("HERDR_AI_MEMORY_SOURCE_CWD", "")
    if not workspace_id or not tab_id or not pane_id or not raw_cwd:
        found = (workspace_id, tab_id, pane_id, raw_cwd)
        raise PluginError(f"restart context {found!r}: expected workspace, tab, pane, and cwd")
    return workspace_id, tab_id, pane_id, Path(raw_cwd).resolve(strict=True)


def _current_pane_record(registry: LaunchRegistry, workspace_id: str, pane_id: str,
                         checkout: Path) -> LaunchRecord:
    records = [record for record in registry.for_workspace(workspace_id)
               if record.pane_id == pane_id and Path(record.checkout_root) == checkout]
    if len(records) != 1:
        raise PluginError(f"current pane launches {len(records)}: expected exactly one managed run")
    return records[0]


def _finalize_current_run(record: LaunchRecord, checkout: Path, database_path: Path,
                          registry: LaunchRegistry, herdr: str, reporter) -> None:
    scope = resolve_scope(checkout)
    rows = WorkstreamRepository(database_path).list_for(scope)
    workstream = next((row for row in rows if row.name == record.workstream_name), None)
    if workstream is None or not workstream.active or workstream.active_run is None:
        registry.remove(checkout, record.workstream_name)
        reporter("Execução já encerrada; iniciando sessão Fresh…")
        return
    terminator = RunTerminator(HerdrClient(herdr), ProcfsInspector(),
                               AiMemoryRunClient(database_path=database_path), registry,
                               reporter=reporter)
    terminator.terminate(workstream, checkout, record.workspace_id)


def _launch_fresh(record: LaunchRecord, registry: LaunchRegistry, herdr: str) -> None:
    if record.agent != "codex":
        raise PluginError(f"managed agent {record.agent!r}: expected 'codex'")
    command = build_agent_command("resume", record.workstream_name, "codex", True)
    HerdrClient(herdr).run(record.pane_id, command)
    registry.save(record)


def _herdr_executable(environment: dict[str, str]) -> str:
    configured = environment.get("HERDR_BIN_PATH")
    if configured:
        return configured
    discovered = shutil.which("herdr")
    return discovered or "herdr"
