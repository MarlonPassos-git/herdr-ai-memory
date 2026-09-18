"""Composition root for external launcher and popup workflow."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .agents import HARNESS_EXECUTABLES, canonical_harness, resolve_picker_harnesses
from .commands import HerdrClient, LayoutBuilder, build_agent_command
from .config import PLUGIN_ID, ensure_config, load_config, plugin_config_dir
from .database import WorkstreamRepository
from .errors import PluginError
from .ai_memory_api import AiMemoryRunClient
from .lifecycle import RunTerminator
from .models import PluginConfig, ProjectScope, Selection
from .processes import ProcfsInspector
from .preflight import require_database, require_executables, require_runtime_context
from .registry import LaunchRecord, LaunchRegistry
from .scope import resolve_scope
from .selector import WorkstreamSelector
from .worktrees import linked_worktree_roots, validate_worktree_branch

def launch_popup(arguments: list[str] | None = None, environment: dict[str, str] | None = None) -> int:
    """Validate pane context and open 80% by 70% picker popup.

    Usage example: ``launch_popup(["--agent", "codex"], dict(os.environ))``.
    """
    try:
        raw_agent = _argument_parser().parse_args(arguments).agent
        agent = canonical_harness(raw_agent) if raw_agent is not None else None
        env = dict(os.environ) if environment is None else dict(environment)
        pane_id, tab_id, workspace_id = _launcher_context(env)
        cwd = Path.cwd().resolve(strict=True)
        herdr = env.get("HERDR_BIN_PATH") or shutil.which("herdr") or "herdr"
        config_dir = plugin_config_dir(herdr)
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
    pane_id, tab_id, workspace_id, cwd = require_runtime_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    agents, initial_agent = _picker_harnesses(environment, config)
    herdr = environment.get("HERDR_BIN_PATH", "herdr")
    require_executables(initial_agent, herdr)
    require_database(config)
    scope = resolve_scope(cwd)
    repository = WorkstreamRepository(config.database_path)
    selector = WorkstreamSelector(
        agents=agents, initial_agent=initial_agent,
        branch_validator=lambda branch: validate_worktree_branch(cwd, branch),
    )
    registry = LaunchRegistry(config_path.parent / "launches.json")
    return _picker_loop(repository, selector, scope, registry, pane_id, tab_id,
                        workspace_id, cwd, initial_agent, herdr, config.database_path)


def _picker_harnesses(environment: dict[str, str], config: PluginConfig) -> tuple[tuple[str, ...], str]:
    raw_preferred = environment.get("HERDR_AI_MEMORY_AGENT")
    preferred = canonical_harness(raw_preferred) if raw_preferred else config.default_agent
    explicit = preferred if raw_preferred else None
    agents = resolve_picker_harnesses(
        config.configured_agents, config.default_agent, explicit, config.auto_detect_agents,
    )
    if preferred in agents:
        return agents, preferred
    if raw_preferred:
        executable = HARNESS_EXECUTABLES[preferred]
        raise PluginError(f"requested agent {preferred!r}: expected executable {executable!r} on PATH")
    return agents, agents[0]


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
    checkout_roots = linked_worktree_roots(cwd)
    workstreams = repository.list_for_roots(scope, checkout_roots)
    selection = selector.choose(workstreams, lambda name: repository.name_exists(scope, name))
    target_cwd = selection.checkout_root or cwd
    record = registry.find(target_cwd, selection.workstream_name or "")
    target_workspace = record.workspace_id if record is not None else workspace_id
    if selection.action == "cancel":
        return True
    if selection.action == "restart_fresh":
        return _restart_fresh(selection, workstreams, registry, pane_id, tab_id,
                              target_workspace, target_cwd, agent, herdr, database_path)
    if selection.action == "terminate":
        _attempt_termination(selection.workstream_name or "", workstreams, target_cwd,
                             target_workspace, herdr, registry, database_path)
        return False
    if selection.worktree_branch is not None:
        _launch_worktree_selection(selection, registry, workspace_id, scope, agent, herdr)
        return True
    if target_cwd != scope.checkout_root:
        _launch_existing_worktree_selection(selection, registry, workspace_id,
                                            target_cwd, scope, agent, herdr)
        return True
    _launch_selection(selection, registry, pane_id, tab_id, workspace_id, cwd,
                      scope, agent, herdr)
    return True


def _restart_fresh(selection: Selection, workstreams, registry: LaunchRegistry,
                   pane_id: str, tab_id: str, workspace_id: str, cwd: Path,
                   agent: str, herdr: str, database_path: Path) -> bool:
    name = selection.workstream_name or ""
    terminated, record = _termination_result(name, workstreams, cwd, workspace_id,
                                             herdr, registry, database_path)
    if not terminated:
        return False
    target_agent = selection.agent or agent
    fresh_selection = Selection("resume", name, True, target_agent)
    if record is not None:
        return _restart_agent_pane(fresh_selection, record, registry, target_agent, herdr)
    scope = resolve_scope(cwd)
    _launch_selection(fresh_selection, registry, pane_id, tab_id,
                      workspace_id, cwd, scope, target_agent, herdr)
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
        print(f"Termination failed: {error}")
        input("Press Enter to return to the list…")
        return False, None


def _launch_selection(selection: Selection, registry: LaunchRegistry, pane_id: str, tab_id: str,
                      workspace_id: str, cwd: Path, scope: ProjectScope,
                      agent: str, herdr: str) -> None:
    client = HerdrClient(herdr)
    _launch_at_target(selection, registry, pane_id, tab_id, workspace_id,
                      cwd, scope, agent, client)


def _launch_worktree_selection(selection: Selection, registry: LaunchRegistry, workspace_id: str,
                               scope: ProjectScope, agent: str, herdr: str) -> None:
    client = HerdrClient(herdr)
    target = client.create_worktree(workspace_id, selection.worktree_branch or "")
    _launch_at_target(selection, registry, target.root_pane_id, target.tab_id,
                      target.workspace_id, target.checkout_root, scope, agent, client)
    client.focus_workspace(target.workspace_id)


def _launch_existing_worktree_selection(selection: Selection, registry: LaunchRegistry,
                                         workspace_id: str, checkout_root: Path,
                                         scope: ProjectScope, agent: str, herdr: str) -> None:
    client = HerdrClient(herdr)
    target = client.open_worktree(workspace_id, checkout_root)
    _launch_at_target(selection, registry, target.root_pane_id, target.tab_id,
                      target.workspace_id, checkout_root, scope, agent, client)
    client.focus_workspace(target.workspace_id)


def _launch_at_target(selection: Selection, registry: LaunchRegistry, pane_id: str, tab_id: str,
                      workspace_id: str, cwd: Path, scope: ProjectScope, agent: str,
                      client: HerdrClient) -> None:
    agent = selection.agent or agent
    command = build_agent_command(selection.action, selection.workstream_name or "",
                                  agent, selection.fresh, scope.workspace, scope.project)

    def record_launch(agent_pane: str) -> None:
        registry.save(LaunchRecord(selection.workstream_name or "", agent,
                                   workspace_id, agent_pane, str(cwd),
                                   scope.workspace, scope.project, pane_id))
    LayoutBuilder(client).apply(pane_id, tab_id, cwd, command, record_launch)


def _restart_agent_pane(selection: Selection, record: LaunchRecord,
                        registry: LaunchRegistry, agent: str, herdr: str) -> bool:
    command = build_agent_command("resume", selection.workstream_name or "", agent, True,
                                  record.ai_memory_workspace, record.ai_memory_project)
    replacement = LaunchRecord(selection.workstream_name or "", agent, record.workspace_id,
                               record.pane_id, record.checkout_root, record.ai_memory_workspace,
                               record.ai_memory_project, record.editor_pane_id)
    try:
        HerdrClient(herdr).run(record.pane_id, command)
        registry.save(replacement)
        return True
    except PluginError as error:
        print(f"Run terminated, but the Fresh session did not start: {error}")
        input("Press Enter to return to the list…")
        return False


def _terminate_selection(name: str, workstreams, cwd: Path, workspace_id: str,
                         herdr: str, registry: LaunchRegistry,
                         database_path: Path) -> LaunchRecord | None:
    named = [item for item in workstreams if item.name == name]
    selected = next((item for item in named if item.checkout_root == cwd), None)
    if selected is None and len(named) == 1:
        selected = named[0]
    if selected is None:
        raise PluginError(f"workstream {(name, str(cwd))!r}: expected selected checkout row")
    terminator = RunTerminator(HerdrClient(herdr), ProcfsInspector(),
                               AiMemoryRunClient(database_path=database_path), registry)
    return terminator.terminate(selected, cwd, workspace_id)


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="herdr-ai-memory")
    parser.add_argument("--agent", metavar="HARNESS")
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


def _open_popup(herdr: str, pane_id: str, tab_id: str, workspace_id: str, cwd: Path,
                agent: str | None) -> int:
    env_values = [
        f"HERDR_AI_MEMORY_SOURCE_PANE={pane_id}", f"HERDR_AI_MEMORY_SOURCE_TAB={tab_id}",
        f"HERDR_AI_MEMORY_SOURCE_WORKSPACE={workspace_id}",
        f"HERDR_AI_MEMORY_SOURCE_CWD={cwd}",
    ]
    if agent is not None:
        env_values.append(f"HERDR_AI_MEMORY_AGENT={agent}")
    command = [herdr, "plugin", "pane", "open", "--plugin", PLUGIN_ID, "--entrypoint", "picker",
               "--cwd", str(cwd)]
    for value in env_values:
        command.extend(["--env", value])
    result = subprocess.run(command, check=False)
    return result.returncode
