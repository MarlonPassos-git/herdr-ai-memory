"""Composition root for external launcher and popup workflow."""

import argparse
from dataclasses import replace
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .agents import HARNESS_EXECUTABLES, canonical_harness, resolve_picker_harnesses
from .commands import HerdrClient, LayoutBuilder, build_agent_command
from .config import PLUGIN_ID, ensure_config, load_config, plugin_config_dir
from .confirmation import wait_for_enter
from .database import WorkstreamRepository
from .errors import PluginError
from .ai_memory_api import AiMemoryRunClient
from .lifecycle import RunTerminator
from .locking import file_lock
from .models import PluginConfig, ProjectScope, Selection
from .processes import ProcfsInspector
from .projects import ProjectSelectionCancelled, resolve_project_scope
from .pane_actions import SHELL_READY_ATTEMPTS, require_idle_launch, require_idle_pane
from .preflight import require_database, require_executables, require_runtime_context
from .registry import LaunchRecord, LaunchRegistry
from .scope import resolve_scope
from .sessions import checkout_lock_path, session_context
from .selector import WorkstreamSelector
from .worktrees import linked_worktree_roots, validate_worktree_branch

def launch_popup(arguments: list[str] | None = None, environment: dict[str, str] | None = None) -> int:
    """Validate pane context and open 80% by 70% picker popup.

    Usage example: ``launch_popup(["--agent", "codex"], dict(os.environ))``.
    """
    try:
        options = _argument_parser().parse_args(arguments)
        raw_agent = options.agent
        agent = canonical_harness(raw_agent) if raw_agent is not None else None
        env = dict(os.environ) if environment is None else dict(environment)
        cwd = Path.cwd().resolve(strict=True)
        herdr = env.get("HERDR_BIN_PATH") or shutil.which("herdr") or "herdr"
        if not _inside_pane(env):
            from .bootstrap import launch_terminal
            return launch_terminal(herdr, cwd, agent, env,
                                   session_name=options.session, new_session=options.new_session)
        if options.session is not None or options.new_session is not None:
            raise PluginError("session selection: run --session or --new-session from a standalone terminal")
        pane_id, tab_id, workspace_id = _launcher_context(env)
        session = session_context(herdr, env)
        config_dir = plugin_config_dir(herdr)
        ensure_config(config_dir / "config.toml")
        return _open_popup(herdr, pane_id, tab_id, workspace_id, cwd, agent, session, env)
    except ProjectSelectionCancelled:
        return 0
    except (PluginError, OSError) as error:
        print(f"herdr-ai-memory: {error}", file=sys.stderr)
        return 1


def run_picker(environment: dict[str, str] | None = None) -> int:
    """Select workstream and apply hdl layout from popup.

    Usage example: ``run_picker(dict(os.environ))``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        return _execute_picker(env)
    except ProjectSelectionCancelled:
        return 0
    except (PluginError, OSError) as error:
        print(f"herdr-ai-memory: {error}", file=sys.stderr)
        wait_for_enter("Press Enter to close…")
        return 1
    finally:
        from .bootstrap import finish_initial_picker
        try:
            finish_initial_picker(env)
        except (KeyError, OSError, PluginError) as error:
            print(f"herdr-ai-memory: initial picker cleanup failed: {error}", file=sys.stderr)


def _execute_picker(environment: dict[str, str]) -> int:
    pane_id, tab_id, workspace_id, cwd = require_runtime_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    agents, initial_agent = _picker_harnesses(environment, config)
    herdr = environment.get("HERDR_BIN_PATH", "herdr")
    require_executables(initial_agent, herdr)
    require_database(config)
    scope = resolve_scope(cwd)
    cwd = scope.checkout_root
    repository = WorkstreamRepository(config.database_path)
    scope = resolve_project_scope(scope, repository, config_path.parent,
                                   api=AiMemoryRunClient(environment, database_path=config.database_path))
    selector = WorkstreamSelector(
        agents=agents, initial_agent=initial_agent,
        branch_validator=lambda branch: validate_worktree_branch(cwd, branch),
    )
    registry = LaunchRegistry(config_path.parent / "launches.json", session_context(herdr, environment))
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
    if selection.action == "cancel":
        return True
    target_cwd = selection.checkout_root or scope.checkout_root
    with file_lock(checkout_lock_path(registry.path.parent, target_cwd)):
        workstreams = repository.list_for_roots(scope, checkout_roots)
        return _execute_selection(selection, workstreams, scope, registry, pane_id, tab_id,
                                  workspace_id, cwd, agent, herdr, database_path)


def _execute_selection(selection, workstreams, scope, registry, pane_id: str, tab_id: str,
                       workspace_id: str, cwd: Path, agent: str, herdr: str,
                       database_path: Path) -> bool:
    target_cwd = selection.checkout_root or cwd
    record = registry.find(target_cwd, selection.workstream_name or "", scope.project_id)
    target_workspace = record.workspace_id if record is not None else workspace_id
    if selection.action == "restart_fresh":
        return _restart_fresh(selection, workstreams, registry, pane_id, tab_id,
                              target_workspace, target_cwd, agent, herdr, database_path, scope)
    if selection.action == "terminate":
        _attempt_termination(selection.workstream_name or "", workstreams, target_cwd,
                             target_workspace, herdr, registry, database_path)
        return False
    if any(row.name == selection.workstream_name and row.active
           and row.checkout_root in {None, target_cwd} for row in workstreams):
        raise PluginError(f"workstream {selection.workstream_name!r}: run is already active; reopen its session")
    if record is not None and registry.session and record.herdr_session is None:
        _require_inactive_legacy_selection(selection, workstreams, target_cwd, registry,
                                           workspace_id, pane_id, cwd, herdr, database_path)
        # An explicit inactive selection starts a new scoped launch. Preserve
        # the legacy record without claiming or reusing its unknown server.
        record = None
    if record is not None:
        if scope.project_id is not None:
            record = replace(record, ai_memory_workspace=scope.workspace,
                             ai_memory_project=scope.project, ai_memory_project_id=scope.project_id)
        from .pane_actions import resume_in_pane
        resume_in_pane(record, selection.agent or agent, selection.fresh, registry, herdr)
        HerdrClient(herdr, session=registry.session).focus_workspace(record.workspace_id)
        return True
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


def _require_inactive_legacy_selection(selection: Selection, workstreams, target_cwd: Path,
                                        registry: LaunchRegistry, workspace_id: str,
                                        pane_id: str, cwd: Path, herdr: str,
                                        database_path: Path) -> None:
    rows = [row for row in workstreams if row.name == selection.workstream_name
            and row.checkout_root in {None, target_cwd}]
    if selection.action != "resume" or len(rows) != 1 or rows[0].active:
        raise PluginError("legacy launch: expected one explicitly selected inactive workstream")
    repository = WorkstreamRepository(database_path)
    if any(row.name == selection.workstream_name
           for row in repository.active_for_checkout(target_cwd)):
        raise PluginError(f"workstream {selection.workstream_name!r}: run is already active; reopen its session")
    client = HerdrClient(herdr, session=registry.session)
    require_idle_pane(client, workspace_id, pane_id, cwd)


def _restart_fresh(selection: Selection, workstreams, registry: LaunchRegistry,
                   pane_id: str, tab_id: str, workspace_id: str, cwd: Path,
                   agent: str, herdr: str, database_path: Path,
                   scope: ProjectScope | None = None) -> bool:
    name = selection.workstream_name or ""
    terminated, record = _termination_result(name, workstreams, cwd, workspace_id,
                                             herdr, registry, database_path, retain_launch=True)
    if not terminated:
        return False
    target_agent = selection.agent or agent
    fresh_selection = Selection("resume", name, True, target_agent)
    if record is not None:
        if scope is not None and scope.project_id is not None:
            record = replace(record, ai_memory_workspace=scope.workspace,
                             ai_memory_project=scope.project, ai_memory_project_id=scope.project_id)
        return _restart_agent_pane(fresh_selection, record, registry, target_agent, herdr)
    scope = scope or resolve_scope(cwd)
    _launch_selection(fresh_selection, registry, pane_id, tab_id,
                      workspace_id, cwd, scope, target_agent, herdr)
    return True


def _attempt_termination(name: str, workstreams, cwd: Path, workspace_id: str,
                         herdr: str, registry: LaunchRegistry, database_path: Path) -> bool:
    return _termination_result(name, workstreams, cwd, workspace_id,
                               herdr, registry, database_path)[0]


def _termination_result(name: str, workstreams, cwd: Path, workspace_id: str,
                        herdr: str, registry: LaunchRegistry,
                        database_path: Path, *, retain_launch: bool = False
                        ) -> tuple[bool, LaunchRecord | None]:
    try:
        record = _terminate_selection(name, workstreams, cwd, workspace_id,
                                      herdr, registry, database_path, retain_launch=retain_launch)
        return True, record
    except PluginError as error:
        print(f"Termination failed: {error}")
        input("Press Enter to return to the list…")
        return False, None


def _launch_selection(selection: Selection, registry: LaunchRegistry, pane_id: str, tab_id: str,
                      workspace_id: str, cwd: Path, scope: ProjectScope,
                      agent: str, herdr: str) -> None:
    client = HerdrClient(herdr, session=registry.session)
    _launch_at_target(selection, registry, pane_id, tab_id, workspace_id,
                      cwd, scope, agent, client)


def _launch_worktree_selection(selection: Selection, registry: LaunchRegistry, workspace_id: str,
                               scope: ProjectScope, agent: str, herdr: str) -> None:
    client = HerdrClient(herdr, session=registry.session)
    target = client.create_worktree(workspace_id, selection.worktree_branch or "")
    _launch_at_target(selection, registry, target.root_pane_id, target.tab_id,
                      target.workspace_id, target.checkout_root, scope, agent, client)
    client.focus_workspace(target.workspace_id)


def _launch_existing_worktree_selection(selection: Selection, registry: LaunchRegistry,
                                         workspace_id: str, checkout_root: Path,
                                         scope: ProjectScope, agent: str, herdr: str) -> None:
    client = HerdrClient(herdr, session=registry.session)
    target = client.open_worktree(workspace_id, checkout_root)
    _launch_at_target(selection, registry, target.root_pane_id, target.tab_id,
                      target.workspace_id, checkout_root, scope, agent, client)
    client.focus_workspace(target.workspace_id)


def _launch_at_target(selection: Selection, registry: LaunchRegistry, pane_id: str, tab_id: str,
                      workspace_id: str, cwd: Path, scope: ProjectScope, agent: str,
                      client: HerdrClient) -> None:
    agent = selection.agent or agent
    command = build_agent_command(selection.action, selection.workstream_name or "",
                                  agent, selection.fresh, scope.workspace, scope.project, scope.project_id)

    def record_launch(agent_pane: str) -> None:
        registry.save(LaunchRecord(selection.workstream_name or "", agent,
                                   workspace_id, agent_pane, str(cwd),
                                   scope.workspace, scope.project, pane_id, registry.session_id,
                                   scope.project_id))
        client.report_workstream(agent_pane, selection.workstream_name)
    LayoutBuilder(client).apply(pane_id, tab_id, cwd, command, record_launch)


def _restart_agent_pane(selection: Selection, record: LaunchRecord,
                        registry: LaunchRegistry, agent: str, herdr: str) -> bool:
    command = build_agent_command("resume", selection.workstream_name or "", agent, True,
                                  record.ai_memory_workspace, record.ai_memory_project,
                                  record.ai_memory_project_id)
    replacement = replace(record, agent=agent)
    try:
        client = HerdrClient(herdr, session=registry.session)
        require_idle_launch(record, registry, client, idle_attempts=SHELL_READY_ATTEMPTS)
        client.run(record.pane_id, command)
        registry.save(replacement)
        client.report_workstream(record.pane_id, replacement.workstream_name)
        return True
    except PluginError as error:
        print(f"Run terminated, but the Fresh session did not start: {error}")
        input("Press Enter to return to the list…")
        return False


def _terminate_selection(name: str, workstreams, cwd: Path, workspace_id: str,
                         herdr: str, registry: LaunchRegistry,
                         database_path: Path, *, retain_launch: bool = False) -> LaunchRecord | None:
    named = [item for item in workstreams if item.name == name]
    selected = next((item for item in named if item.checkout_root == cwd), None)
    if selected is None and len(named) == 1:
        selected = named[0]
    if selected is None:
        raise PluginError(f"workstream {(name, str(cwd))!r}: expected selected checkout row")
    terminator = RunTerminator(HerdrClient(herdr, session=registry.session), ProcfsInspector(),
                               AiMemoryRunClient(database_path=database_path), registry)
    return terminator.terminate(selected, cwd, workspace_id, retain_launch=retain_launch)


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="herdr-ai-memory")
    parser.add_argument("--agent", metavar="HARNESS")
    sessions = parser.add_mutually_exclusive_group()
    sessions.add_argument("--session", metavar="NAME", help="connect to an existing Herdr session")
    sessions.add_argument("--new-session", metavar="NAME", help="create a separate named Herdr session")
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


def _inside_pane(environment: dict[str, str]) -> bool:
    fields = ("HERDR_ENV", "HERDR_PANE_ID", "HERDR_TAB_ID", "HERDR_WORKSPACE_ID")
    if not any(key in environment for key in fields):
        return False
    _launcher_context(environment)
    return True


def _open_popup(herdr: str, pane_id: str, tab_id: str, workspace_id: str, cwd: Path,
                agent: str | None, session, environment: dict[str, str], runner=None) -> int:
    env_values = [
        f"HERDR_AI_MEMORY_SOURCE_PANE={pane_id}", f"HERDR_AI_MEMORY_SOURCE_TAB={tab_id}",
        f"HERDR_AI_MEMORY_SOURCE_WORKSPACE={workspace_id}",
        f"HERDR_AI_MEMORY_SOURCE_CWD={cwd}",
    ]
    if agent is not None:
        env_values.append(f"HERDR_AI_MEMORY_AGENT={agent}")
    if environment.get("HERDR_AI_MEMORY_BOOTSTRAP_TOKEN"):
        env_values.append("HERDR_AI_MEMORY_BOOTSTRAP_TOKEN=" + environment["HERDR_AI_MEMORY_BOOTSTRAP_TOKEN"])
    command = [herdr, "plugin", "pane", "open", "--plugin", PLUGIN_ID, "--entrypoint", "picker",
               "--cwd", str(cwd)]
    for value in env_values:
        command.extend(["--env", value])
    execute = subprocess.run if runner is None else runner
    try:
        result = execute(command, check=False, env=session.environment(environment),
                         capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PluginError(f"Herdr picker popup failed: {error}") from error
    if result.returncode:
        raise PluginError(f"Herdr picker popup failed: {result.stderr.strip()}")
    return result.returncode
