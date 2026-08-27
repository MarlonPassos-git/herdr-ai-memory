"""Composition root for external launcher and popup workflow."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .agents import canonical_harness
from .commands import HerdrClient, LayoutBuilder, build_agent_command
from .config import ensure_config, load_config
from .database import WorkstreamRepository
from .errors import PluginError
from .ai_memory_api import AiMemoryRunClient
from .lifecycle import RunTerminator
from .models import Selection
from .processes import ProcfsInspector
from .preflight import require_database, require_executables, require_runtime_context
from .registry import LaunchRecord, LaunchRegistry
from .scope import resolve_scope
from .selector import WorkstreamSelector

PLUGIN_ID = "marlonpassos.herdr-ai-memory"


def launch_popup(arguments: list[str] | None = None, environment: dict[str, str] | None = None) -> int:
    """Validate pane context and open 80% by 70% picker popup.

    Usage example: ``launch_popup(["--agent", "codex"], dict(os.environ))``.
    """
    try:
        agent = canonical_harness(_argument_parser().parse_args(arguments).agent)
        env = dict(os.environ) if environment is None else dict(environment)
        pane_id, tab_id, workspace_id = _launcher_context(env)
        cwd = Path.cwd().resolve(strict=True)
        herdr = env.get("HERDR_BIN_PATH") or shutil.which("herdr") or "herdr"
        config_dir = _plugin_config_dir(herdr)
        ensure_config(config_dir / "config.toml")
        return _open_popup(herdr, pane_id, tab_id, workspace_id, cwd, agent)
    except PluginError as error:
        print(f"herdr-ai-memory: {error}", file=sys.stderr)
        return 1


def run_picker(environment: dict[str, str] | None = None) -> int:
    """Select workstream and apply hdl layout from popup.

    Usage example: ``run_picker(dict(os.environ))``.
    """
    try:
        return _execute_picker(dict(os.environ) if environment is None else dict(environment))
    except (PluginError, OSError) as error:
        print(f"herdr-ai-memory: {error}", file=sys.stderr)
        return 1


def _execute_picker(environment: dict[str, str]) -> int:
    agent = canonical_harness(environment.get("HERDR_AI_MEMORY_AGENT", "codex"))
    pane_id, tab_id, workspace_id, cwd = require_runtime_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    herdr = environment.get("HERDR_BIN_PATH", "herdr")
    require_executables(agent, herdr)
    require_database(config)
    scope = resolve_scope(cwd)
    repository = WorkstreamRepository(config.database_path)
    selector = WorkstreamSelector()
    registry = LaunchRegistry(config_path.parent / "launches.json")
    return _picker_loop(repository, selector, scope, registry, pane_id, tab_id,
                        workspace_id, cwd, agent, herdr, config.database_path)


def _picker_loop(repository, selector, scope, registry, pane_id: str, tab_id: str,
                 workspace_id: str, cwd: Path, agent: str, herdr: str, database_path: Path) -> int:
    while True:
        done = _run_picker_action(repository, selector, scope, registry, pane_id, tab_id,
                                  workspace_id, cwd, agent, herdr, database_path)
        if done:
            return 0


def _run_picker_action(repository, selector, scope, registry, pane_id: str, tab_id: str,
                       workspace_id: str, cwd: Path, agent: str, herdr: str,
                       database_path: Path) -> bool:
    workstreams = repository.list_for(scope)
    selection = selector.choose(workstreams, lambda name: repository.name_exists(scope, name))
    if selection.action == "cancel":
        return True
    if selection.action == "restart_fresh":
        return _restart_fresh(selection, workstreams, registry, pane_id, tab_id,
                              workspace_id, cwd, agent, herdr, database_path)
    if selection.action in {"terminate", "terminate_and_close"}:
        terminated = _attempt_termination(selection.workstream_name or "", workstreams, cwd,
                                          workspace_id, herdr, registry, database_path)
        if selection.action == "terminate_and_close" and terminated:
            return _attempt_workspace_close(workspace_id, herdr)
        return False
    _launch_selection(selection, registry, pane_id, tab_id, workspace_id, cwd, agent, herdr)
    return True


def _restart_fresh(selection: Selection, workstreams, registry: LaunchRegistry,
                   pane_id: str, tab_id: str, workspace_id: str, cwd: Path,
                   agent: str, herdr: str, database_path: Path) -> bool:
    name = selection.workstream_name or ""
    terminated, record = _termination_result(name, workstreams, cwd, workspace_id,
                                             herdr, registry, database_path)
    if not terminated:
        return False
    fresh_selection = Selection("resume", name, True)
    if record is not None:
        return _restart_agent_pane(fresh_selection, record, registry, agent, herdr)
    _launch_selection(fresh_selection, registry, pane_id, tab_id,
                      workspace_id, cwd, agent, herdr)
    return True


def _attempt_termination(name: str, workstreams, cwd: Path, workspace_id: str,
                         herdr: str, registry: LaunchRegistry, database_path: Path) -> bool:
    return _termination_result(name, workstreams, cwd, workspace_id,
                               herdr, registry, database_path)[0]


def _termination_result(name: str, workstreams, cwd: Path, workspace_id: str,
                        herdr: str, registry: LaunchRegistry,
                        database_path: Path) -> tuple[bool, LaunchRecord | None]:
    try:
        record = _terminate_selection(name, workstreams, cwd, workspace_id,
                                      herdr, registry, database_path)
        return True, record
    except PluginError as error:
        print(f"Erro ao encerrar: {error}")
        input("Pressione Enter para voltar à lista…")
        return False, None


def _attempt_workspace_close(workspace_id: str, herdr: str) -> bool:
    try:
        HerdrClient(herdr).close_workspace(workspace_id)
        return True
    except PluginError as error:
        print(f"Execução finalizada, mas workspace {workspace_id!r} não fechou: {error}")
        input("Pressione Enter para voltar à lista…")
        return False


def _launch_selection(selection, registry: LaunchRegistry, pane_id: str, tab_id: str,
                      workspace_id: str, cwd: Path, agent: str, herdr: str) -> None:
    command = build_agent_command(selection.action, selection.workstream_name or "",
                                  agent, selection.fresh)
    def record_launch(agent_pane: str) -> None:
        registry.save(LaunchRecord(selection.workstream_name or "", agent,
                                   workspace_id, agent_pane, str(cwd)))
    LayoutBuilder(HerdrClient(herdr)).apply(pane_id, tab_id, cwd, command, record_launch)


def _restart_agent_pane(selection: Selection, record: LaunchRecord,
                        registry: LaunchRegistry, agent: str, herdr: str) -> bool:
    command = build_agent_command("resume", selection.workstream_name or "", agent, True)
    replacement = LaunchRecord(selection.workstream_name or "", agent, record.workspace_id,
                               record.pane_id, record.checkout_root)
    try:
        HerdrClient(herdr).run(record.pane_id, command)
        registry.save(replacement)
        return True
    except PluginError as error:
        print(f"Execução encerrada, mas sessão Fresh não iniciou: {error}")
        input("Pressione Enter para voltar à lista…")
        return False


def _terminate_selection(name: str, workstreams, cwd: Path, workspace_id: str,
                         herdr: str, registry: LaunchRegistry,
                         database_path: Path) -> LaunchRecord | None:
    selected = next((item for item in workstreams if item.name == name), None)
    if selected is None:
        raise PluginError(f"workstream {name!r}: expected selected row in refreshed list")
    terminator = RunTerminator(HerdrClient(herdr), ProcfsInspector(),
                               AiMemoryRunClient(database_path=database_path), registry)
    return terminator.terminate(selected, cwd, workspace_id)


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="herdr-ai-memory")
    parser.add_argument("--agent", default="codex", metavar="HARNESS")
    return parser


def _launcher_context(environment: dict[str, str]) -> tuple[str, str, str]:
    if environment.get("HERDR_ENV") != "1":
        raise PluginError(f"HERDR_ENV {environment.get('HERDR_ENV')!r}: expected '1' inside Herdr pane")
    pane_id = environment.get("HERDR_PANE_ID", "")
    tab_id = environment.get("HERDR_TAB_ID", "")
    workspace_id = environment.get("HERDR_WORKSPACE_ID", "")
    if not pane_id or not tab_id or not workspace_id:
        found = (pane_id, tab_id, workspace_id)
        raise PluginError(f"pane context {found!r}: expected HERDR_PANE_ID, HERDR_TAB_ID, and HERDR_WORKSPACE_ID")
    return pane_id, tab_id, workspace_id


def _plugin_config_dir(herdr: str) -> Path:
    result = subprocess.run(
        [herdr, "plugin", "config-dir", PLUGIN_ID], check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise PluginError(f"herdr config-dir failed: {result.stderr.strip()}")
    return Path(result.stdout.strip()).resolve()


def _open_popup(herdr: str, pane_id: str, tab_id: str, workspace_id: str, cwd: Path, agent: str) -> int:
    env_values = [
        f"HERDR_AI_MEMORY_SOURCE_PANE={pane_id}", f"HERDR_AI_MEMORY_SOURCE_TAB={tab_id}",
        f"HERDR_AI_MEMORY_SOURCE_WORKSPACE={workspace_id}",
        f"HERDR_AI_MEMORY_SOURCE_CWD={cwd}", f"HERDR_AI_MEMORY_AGENT={agent}",
    ]
    command = [herdr, "plugin", "pane", "open", "--plugin", PLUGIN_ID, "--entrypoint", "picker",
               "--cwd", str(cwd)]
    for value in env_values:
        command.extend(["--env", value])
    result = subprocess.run(command, check=False)
    return result.returncode
