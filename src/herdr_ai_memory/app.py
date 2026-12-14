"""Composition root for external launcher and popup workflow."""

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from .agents import HARNESS_EXECUTABLES, canonical_harness, resolve_picker_harnesses
from .ai_memory_api import AiMemoryRunClient
from .codex_profiles import codex_home, interactive_profiles, require_profiles
from .commands import HerdrClient, LayoutBuilder, build_agent_command, report_launch
from .config import PLUGIN_ID, ensure_config, load_config, plugin_config_dir
from .confirmation import wait_for_enter
from .database import WorkstreamRepository
from .diagnostics import record_failure
from .errors import PluginError
from .lifecycle import RunTerminator
from .locking import file_lock
from .models import CodexProfiles, PluginConfig, ProjectScope, Selection, WorktreeTarget
from .pane_actions import SHELL_READY_ATTEMPTS, require_idle_launch, require_idle_pane
from .preflight import require_database, require_executables, require_runtime_context
from .processes import ProcfsInspector
from .projects import ProjectSelectionCancelled, resolve_project_scope
from .registry import LaunchRecord, LaunchRegistry
from .scope import resolve_scope
from .selector import WorkstreamSelector
from .sessions import checkout_lock_path, session_context
from .worktrees import (
    GitCheckout,
    discover_worktrees,
    require_checkout,
    validate_worktree_branch,
    worktree_repository_root,
)


def launch_popup(arguments: list[str] | None = None, environment: dict[str, str] | None = None) -> int:
    """Validate pane context and open 80% by 70% picker popup.

    Usage example: ``launch_popup(["--agent", "codex"], dict(os.environ))``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        options = _argument_parser().parse_args(arguments)
        raw_agent = options.agent
        agent = canonical_harness(raw_agent) if raw_agent is not None else None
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
        record_failure(env, "open_workstream_picker", error)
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
        record_failure(env, "workstream_picker", error)
        print(f"herdr-ai-memory: {error}", file=sys.stderr)
        wait_for_enter("Press Enter to close…")
        return 1
    finally:
        from .bootstrap import finish_initial_picker
        try:
            finish_initial_picker(env)
        except (KeyError, OSError, PluginError) as error:
            record_failure(env, "workstream_picker_cleanup", error)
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
        profiles_home=codex_home(environment),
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
    worktrees = discover_worktrees(cwd)
    source = next((item.checkout for item in worktrees if item.checkout.root == cwd), None)
    checkout_roots = tuple(item.checkout.root for item in worktrees) or (cwd,)
    openable = tuple(item for item in worktrees if item.checkout.root != cwd)
    workstreams = repository.list_for_roots(scope, checkout_roots)
    selection = selector.choose(workstreams, lambda name: repository.name_exists(scope, name),
                                existing_worktrees=openable)
    if selection.action == "cancel":
        return True
    target_cwd = selection.checkout_root or scope.checkout_root
    with file_lock(checkout_lock_path(registry.path.parent, target_cwd)):
        if selection.action == "open_worktree":
            chosen = next((item.checkout for item in openable if item.checkout.root == target_cwd), None)
            if chosen is None:
                raise PluginError(f"checkout {target_cwd}: expected a listed Git worktree")
            client = HerdrClient(herdr, session=registry.session)
            require_checkout(cwd, chosen.repository_id)
            target = _open_existing_worktree(client, chosen)
            client.focus_workspace(target.workspace_id)
            return True
        workstreams = repository.list_for_roots(scope, checkout_roots)
        return _execute_selection(selection, workstreams, scope, registry, pane_id, tab_id,
                                  workspace_id, cwd, agent, herdr, database_path, source, selector)


def _execute_selection(selection, workstreams, scope, registry, pane_id: str, tab_id: str,
                       workspace_id: str, cwd: Path, agent: str, herdr: str,
                       database_path: Path, source: GitCheckout | None,
                       selector: WorkstreamSelector | None = None) -> bool:
    target_cwd = selection.checkout_root or cwd
    record = registry.find(target_cwd, selection.workstream_name or "", scope.project_id)
    previously_launched = record
    target_workspace = record.workspace_id if record is not None else workspace_id
    if selection.action == "terminate":
        _attempt_termination(selection.workstream_name or "", workstreams, target_cwd,
                             target_workspace, herdr, registry, database_path)
        return False
    checkout = require_checkout(target_cwd, source.repository_id if source else None)
    if selection.action == "restart_fresh":
        return _restart_fresh(selection, workstreams, registry, pane_id, tab_id,
                              target_workspace, target_cwd, agent, herdr, database_path, scope, checkout)
    if any(row.name == selection.workstream_name and row.active
           and row.checkout_root in {None, target_cwd} for row in workstreams):
        raise PluginError(f"workstream {selection.workstream_name!r}: run is already active; reopen its session")
    if _resume_recorded_selection(selection, workstreams, scope, registry, pane_id,
                                  workspace_id, cwd, target_cwd, agent, herdr, database_path, record):
        return True
    target_agent = selection.agent or agent
    if selector is not None:
        selection = _prepare_unrecorded_selection(
            selector, selection, target_agent, target_cwd, previously_launched, registry, scope,
        )
        if selection.action == "cancel":
            return True
    if target_agent == "codex":
        require_profiles(selection.codex_profiles)
    _launch_unrecorded_selection(selection, registry, scope, pane_id, tab_id,
                                 workspace_id, cwd, target_cwd, agent, herdr, checkout)
    return True


def _resume_recorded_selection(selection, workstreams, scope, registry, pane_id, workspace_id,
                               cwd, target_cwd, agent, herdr, database_path, record):
    if record is None:
        return False
    if registry.session and record.herdr_session is None:
        # An explicit inactive selection can start a new scoped launch. Keep
        # the legacy record with its original, unidentified server.
        _require_inactive_legacy_selection(selection, workstreams, target_cwd, registry,
                                           workspace_id, pane_id, cwd, herdr, database_path)
        return False
    if scope.project_id is not None:
        record = replace(record, ai_memory_workspace=scope.workspace,
                         ai_memory_project=scope.project, ai_memory_project_id=scope.project_id)
    from .pane_actions import resume_in_pane
    target = selection.agent or agent
    profiles = record.codex_profiles
    if target == "codex" and profiles is not None:
        profiles = interactive_profiles(profiles, target_cwd)
        if profiles is None:
            return True
    resume_in_pane(record, target, selection.fresh, registry, herdr, profiles=profiles)
    HerdrClient(herdr, session=registry.session).focus_workspace(record.workspace_id)
    return True


def _launch_unrecorded_selection(selection, registry, scope, pane_id, tab_id, workspace_id,
                                 cwd, target_cwd, agent, herdr, checkout):
    if selection.worktree_branch is not None:
        _launch_worktree_selection(selection, registry, scope, agent, herdr, checkout)
        return
    if target_cwd != scope.checkout_root:
        _launch_existing_worktree_selection(selection, registry, target_cwd, scope, agent, herdr, checkout)
        return
    _launch_selection(selection, registry, pane_id, tab_id, workspace_id, cwd,
                      scope, agent, herdr, checkout)


def _prepare_unrecorded_selection(selector, selection, target_agent, target_cwd,
                                  previously_launched, registry, scope):
    saved = None
    if target_agent == "codex" and selection.action == "resume":
        if previously_launched is not None:
            saved = previously_launched.codex_profiles or CodexProfiles()
        else:
            saved = registry.saved_codex_profiles(target_cwd, selection.workstream_name or "", scope.project_id)
    return selector.prepare_codex_launch(selection, target_agent, target_cwd, saved)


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
                   scope: ProjectScope | None = None, checkout: GitCheckout | None = None) -> bool:
    name = selection.workstream_name or ""
    target_agent = selection.agent or agent
    previous = registry.find(cwd, name, scope.project_id if scope is not None else None)
    profiles = None
    if previous is not None and target_agent == "codex" and previous.codex_profiles is not None:
        profiles = interactive_profiles(previous.codex_profiles, cwd)
        if profiles is None:
            return True
    terminated, record = _termination_result(name, workstreams, cwd, workspace_id,
                                             herdr, registry, database_path, retain_launch=True)
    if not terminated:
        return False
    fresh_selection = Selection("resume", name, True, target_agent, codex_profiles=profiles)
    if record is not None:
        if scope is not None and scope.project_id is not None:
            record = replace(record, ai_memory_workspace=scope.workspace,
                             ai_memory_project=scope.project, ai_memory_project_id=scope.project_id)
        return _restart_agent_pane(fresh_selection, record, registry, target_agent, herdr)
    scope = scope or resolve_scope(cwd)
    _launch_selection(fresh_selection, registry, pane_id, tab_id,
                      workspace_id, cwd, scope, target_agent, herdr, checkout)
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
        record_failure(os.environ, "terminate_workstream", error, workspace_id=workspace_id, workstream=name)
        print(f"Termination failed: {error}")
        input("Press Enter to return to the list…")
        return False, None


def _launch_selection(selection: Selection, registry: LaunchRegistry, pane_id: str, tab_id: str,
                      workspace_id: str, cwd: Path, scope: ProjectScope,
                      agent: str, herdr: str, checkout: GitCheckout | None = None) -> None:
    client = HerdrClient(herdr, session=registry.session)
    _launch_at_target(selection, registry, pane_id, tab_id, workspace_id,
                      cwd, scope, agent, client, checkout)


def _launch_worktree_selection(selection: Selection, registry: LaunchRegistry,
                               scope: ProjectScope, agent: str, herdr: str,
                               source: GitCheckout | None) -> None:
    if source is None:
        raise PluginError(f"checkout {scope.checkout_root}: expected a Git repository to create a worktree")
    client = HerdrClient(herdr, session=registry.session)
    target = client.create_worktree(_worktree_source(client, source), selection.worktree_branch or "")
    if target.checkout_root == source.root:
        raise PluginError(f"checkout {target.checkout_root}: expected a new linked worktree")
    with file_lock(checkout_lock_path(registry.path.parent, target.checkout_root)):
        checkout = require_checkout(target.checkout_root, source.repository_id)
        worktree = next((item for item in discover_worktrees(target.checkout_root)
                         if item.checkout == checkout), None)
        if worktree is None or worktree.branch != selection.worktree_branch:
            found = (worktree.branch or worktree.commit) if worktree else None
            raise PluginError(f"checkout {target.checkout_root}: found ref {found!r}; "
                              f"expected branch {selection.worktree_branch!r}")
        _launch_at_target(selection, registry, target.root_pane_id, target.tab_id,
                          target.workspace_id, target.checkout_root, scope, agent, client, checkout)
        client.focus_workspace(target.workspace_id)


def _worktree_source(client: HerdrClient, checkout: GitCheckout) -> str | Path:
    primary = worktree_repository_root(checkout.root)
    if primary is None:
        raise PluginError(f"checkout {checkout.root}: expected a primary Git repository")
    require_checkout(primary, checkout.repository_id)
    return client.worktree_source(primary)


def _open_existing_worktree(client: HerdrClient, checkout: GitCheckout) -> WorktreeTarget:
    require_checkout(checkout.root, checkout.repository_id)
    target = client.open_worktree(_worktree_source(client, checkout), checkout.root)
    require_checkout(checkout.root, checkout.repository_id, observed=target.checkout_root)
    return target


def _launch_existing_worktree_selection(selection: Selection, registry: LaunchRegistry,
                                         checkout_root: Path, scope: ProjectScope, agent: str,
                                         herdr: str, checkout: GitCheckout | None) -> None:
    if checkout is None:
        raise PluginError(f"checkout {checkout_root}: expected a linked Git worktree")
    client = HerdrClient(herdr, session=registry.session)
    target = _open_existing_worktree(client, checkout)
    _launch_at_target(selection, registry, target.root_pane_id, target.tab_id,
                      target.workspace_id, checkout_root, scope, agent, client, checkout)
    client.focus_workspace(target.workspace_id)


def _launch_at_target(selection: Selection, registry: LaunchRegistry, pane_id: str, tab_id: str,
                      workspace_id: str, cwd: Path, scope: ProjectScope, agent: str,
                      client: HerdrClient, checkout: GitCheckout | None) -> None:
    agent = selection.agent or agent
    command = build_agent_command(selection.action, selection.workstream_name or "",
                                  agent, selection.fresh, scope.workspace, scope.project, scope.project_id,
                                  linked_worktree=bool(checkout and checkout.linked),
                                  codex_profiles=selection.codex_profiles)

    def check_launch(agent_pane: str) -> None:
        if checkout is not None:
            require_idle_pane(client, workspace_id, agent_pane, cwd, idle_attempts=SHELL_READY_ATTEMPTS,
                              repository_id=checkout.repository_id)

    def record_launch(agent_pane: str) -> None:
        record = LaunchRecord(selection.workstream_name or "", agent, workspace_id, agent_pane, str(cwd),
                              scope.workspace, scope.project, pane_id, registry.session_id,
                              scope.project_id, checkout.repository_id if checkout else None,
                              selection.codex_profiles)
        registry.save(record)
        report_launch(client, record)
    LayoutBuilder(client).apply(pane_id, tab_id, cwd, command, record_launch,
                                before_agent_start=check_launch)


def _restart_agent_pane(selection: Selection, record: LaunchRecord,
                        registry: LaunchRegistry, agent: str, herdr: str) -> bool:
    replacement = replace(record, agent=agent, codex_resume_id=None,
                          codex_profiles=selection.codex_profiles or record.codex_profiles)
    try:
        if agent == "codex":
            require_profiles(replacement.codex_profiles)
        client = HerdrClient(herdr, session=registry.session)
        checkout, _ = require_idle_launch(record, registry, client, idle_attempts=SHELL_READY_ATTEMPTS)
        if checkout is not None:
            replacement = replace(replacement, git_repository_id=checkout.repository_id)
        command = build_agent_command("resume", selection.workstream_name or "", agent, True,
                                      record.ai_memory_workspace, record.ai_memory_project,
                                      record.ai_memory_project_id,
                                      linked_worktree=bool(checkout and checkout.linked),
                                      codex_profiles=replacement.codex_profiles)
        client.run(record.pane_id, command)
        registry.save(replacement)
        report_launch(client, replacement, previous_profiles=record.codex_profiles)
        return True
    except PluginError as error:
        record_failure(os.environ, "picker_restart_fresh", error, workspace_id=record.workspace_id,
                       pane_id=record.pane_id, workstream=record.workstream_name)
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
