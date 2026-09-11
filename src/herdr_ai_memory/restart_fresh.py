"""Restart one plugin-managed AI agent inside its current Herdr pane."""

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
from .models import Workstream
from .processes import ProcfsInspector, parse_local_lease_pid
from .registry import LaunchRecord, LaunchRegistry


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
    if reader("Restart AI Agent Fresh? [y/N] ") not in {"y", "Y"}:
        return 0
    try:
        _restart_confirmed_run(env, reporter)
        return 0
    except (PluginError, OSError) as error:
        reporter(f"Restart AI Agent Fresh falhou: {error}")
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
    record = _workspace_record(registry, workspace_id, pane_id, checkout)
    repository = WorkstreamRepository(config.database_path)
    herdr = _herdr_executable(environment)
    record = _finalize_restart_target(record, repository.active_for_checkout(checkout),
                                      checkout, config.database_path, workspace_id, pane_id,
                                      registry, herdr, reporter)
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


def _workspace_record(registry: LaunchRegistry, workspace_id: str, pane_id: str,
                      checkout: Path) -> LaunchRecord | None:
    records = [record for record in registry.for_workspace(workspace_id)
               if Path(record.checkout_root) == checkout]
    focused = [record for record in records if record.pane_id == pane_id]
    if len(focused) == 1:
        return focused[0]
    if len(focused) > 1:
        identities = [(record.workstream_name, record.agent) for record in focused]
        raise PluginError(
            f"focused pane managed launches {identities!r}: expected exactly one agent run",
        )
    if len(records) > 1:
        identities = [(record.workstream_name, record.agent, record.pane_id) for record in records]
        raise PluginError(
            f"workspace managed launches {identities!r}: expected exactly one run for checkout "
            "when focused outside an agent pane",
        )
    return records[0] if records else None


def _finalize_restart_target(record: LaunchRecord | None, active_runs: list[Workstream],
                             checkout: Path, database_path: Path, workspace_id: str,
                             pane_id: str, registry: LaunchRegistry, herdr: str,
                             reporter) -> LaunchRecord:
    if not active_runs and record is not None:
        registry.remove(checkout, record.workstream_name)
        reporter("Execução já encerrada; iniciando sessão Fresh…")
        return record
    candidates = _record_candidates(record, active_runs)
    client, procfs = HerdrClient(herdr), ProcfsInspector()
    workstream = (_recorded_workstream(record, candidates) if record is not None
                  else _active_workspace_workstream(candidates, workspace_id, checkout,
                                                    client, procfs))
    terminator = _run_terminator(client, procfs, database_path, registry, reporter)
    recovered = terminator.terminate(workstream, checkout, workspace_id)
    if recovered is None:
        raise PluginError(f"pane {pane_id!r}: expected recoverable managed launch")
    return recovered


def _recorded_workstream(record: LaunchRecord, candidates: list[Workstream]) -> Workstream:
    if len(candidates) != 1:
        names = [(run.workspace_name, run.name) for run in candidates]
        raise PluginError(f"recorded managed runs {names!r}: expected exactly one active identity")
    return candidates[0]


def _record_candidates(record: LaunchRecord | None,
                       active_runs: list[Workstream]) -> list[Workstream]:
    if record is None:
        return active_runs
    return [run for run in active_runs if run.name == record.workstream_name and (
        record.ai_memory_workspace is None or run.workspace_name == record.ai_memory_workspace)]


def _active_workspace_workstream(candidates: list[Workstream], workspace_id: str,
                                 checkout: Path, herdr: HerdrClient,
                                 procfs: ProcfsInspector) -> Workstream:
    matches: list[tuple[Workstream, str]] = []
    for pane in herdr.list_panes(workspace_id):
        pane_id = pane.get("pane_id")
        if not isinstance(pane_id, str) or not pane_id:
            raise PluginError(f"pane id {pane_id!r}: expected non-empty string")
        info = herdr.process_info(pane_id)
        matches.extend((run, pane_id) for run in candidates
                       if _run_owns_pane(run, checkout, info, procfs))
    if len(matches) != 1:
        identities = [(run.workspace_name, run.name, run.latest_agent, pane_id)
                      for run, pane_id in matches]
        raise PluginError(
            f"workspace managed runs {identities!r}: expected exactly one certified agent run",
        )
    return matches[0][0]


def _run_owns_pane(workstream: Workstream, checkout: Path, info: dict,
                   procfs: ProcfsInspector) -> bool:
    if workstream.active_run is None:
        return False
    try:
        wrapper = procfs.snapshot(parse_local_lease_pid(workstream.active_run.lease_owner))
    except PluginError:
        return False
    shell_pid = info.get("shell_pid")
    expected_group = info.get("foreground_process_group_id")
    return (wrapper is not None and isinstance(shell_pid, int) and wrapper.cwd == checkout
            and wrapper.process_group == expected_group and procfs.descends_from(wrapper.pid, shell_pid))


def _run_terminator(client: HerdrClient, procfs: ProcfsInspector,
                    database_path: Path, registry: LaunchRegistry,
                    reporter) -> RunTerminator:
    api = AiMemoryRunClient(database_path=database_path)
    return RunTerminator(client, procfs, api, registry, reporter=reporter)


def _launch_fresh(record: LaunchRecord, registry: LaunchRegistry, herdr: str) -> None:
    command = build_agent_command("resume", record.workstream_name, record.agent, True,
                                  record.ai_memory_workspace, record.ai_memory_project)
    HerdrClient(herdr).run(record.pane_id, command)
    registry.save(record)


def _herdr_executable(environment: dict[str, str]) -> str:
    configured = environment.get("HERDR_BIN_PATH")
    if configured:
        return configured
    discovered = shutil.which("herdr")
    return discovered or "herdr"
