"""Replace a managed workstream in its existing Herdr agent pane."""

from dataclasses import replace
import os
from pathlib import Path

from .agents import resolve_picker_harnesses
from .codex_profiles import codex_home, require_profiles
from .commands import HerdrClient, build_agent_command, report_launch
from .config import load_config
from .confirmation import confirm, read_confirmation_key, wait_for_enter
from .database import WorkstreamRepository
from .diagnostics import record_failure
from .errors import PluginError
from .locking import file_lock
from .models import ProjectScope, Selection
from .pane_actions import (
    confirmation_context, finalize_active_run, herdr_executable, record_candidates,
    require_idle_launch, require_idle_pane, resume_in_pane, workspace_record,
)
from .preflight import require_database, require_executables
from .registry import LaunchRecord, LaunchRegistry
from .projects import ProjectSelectionCancelled, record_scope, resolve_project_scope
from .scope import resolve_scope
from .selector import WorkstreamSelector, validate_new_name
from .sessions import checkout_lock_path, session_context
from .startup import _is_idle_shell, _require_pane


def confirm_switch_workstream(environment: dict[str, str] | None = None,
                              selector: WorkstreamSelector | None = None,
                              reader=read_confirmation_key, reporter=print,
                              waiter=wait_for_enter) -> int:
    """Choose a different workstream and reuse the certified agent pane.

    Active source runs require confirmation and official finalization. Selecting
    a destination never moves another pane's launch or terminates its run.
    Usage example: ``confirm_switch_workstream(dict(os.environ))``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        _switch_workstream(env, selector, reader, reporter)
        return 0
    except ProjectSelectionCancelled:
        return 0
    except (PluginError, OSError) as error:
        record_failure(env, "switch_workstream", error)
        reporter(f"Switch workstream failed: {error}")
        waiter("Press Enter to close…")
        return 1


def _switch_workstream(environment, selector, reader, reporter) -> None:
    workspace_id, _, pane_id, checkout = confirmation_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    require_database(config)
    herdr = herdr_executable(environment)
    registry = LaunchRegistry(config_path.parent / "launches.json", session_context(herdr, environment))
    repository = WorkstreamRepository(config.database_path)
    profiles_home = codex_home(environment)
    with file_lock(checkout_lock_path(config_path.parent, checkout)):
        record = workspace_record(registry, workspace_id, pane_id, checkout)
        if record is None:
            client = HerdrClient(herdr, session=registry.session)
            if _is_idle_shell(client.process_info(pane_id)):
                _start_unassigned_pane(registry, repository, client, workspace_id, pane_id,
                                        checkout, config, selector, reporter, profiles_home)
                return
        candidates = record_candidates(record, repository.active_for_checkout(checkout))
        if record is None and len(candidates) != 1:
            raise PluginError(
                f"pane {pane_id!r}: no recorded or unique active managed launch; "
                "focus the idle agent pane and choose Switch workstream from prefix+m",
            )
        scope = _source_scope(record, candidates, checkout)
        scope = resolve_project_scope(scope, repository, config_path.parent)
        current = record.workstream_name if record is not None else candidates[0].name
        initial = record.agent if record is not None else candidates[0].latest_agent
        choice = _choose_destination(config, scope, repository, registry, selector,
                                     current, initial, profiles_home=profiles_home)
        if choice is None:
            return
        selection, agent, agents = choice
        _require_target(selection, scope, repository, registry, agents)
        require_executables(agent, herdr)
        if candidates:
            prompt = (f"Terminate and sync '{current}' before switching to "
                      f"'{selection.workstream_name}' in the same pane? [y/N] ")
            if not confirm(prompt, reader):
                return
        # Both the destination and the source lease may change while choosing
        # or confirming. Re-read them before any process is interrupted.
        _require_target(selection, scope, repository, registry, agents)
        if agent == "codex":
            require_profiles(selection.codex_profiles)
        active_runs = repository.active_for_checkout(checkout)
        current_candidates = record_candidates(record, active_runs)
        if [row.active_run for row in current_candidates] != [row.active_run for row in candidates]:
            raise PluginError("source run changed: expected the selected launch; reopen Switch workstream")
        if candidates:
            record = finalize_active_run(record, active_runs, checkout, config.database_path,
                                         workspace_id, pane_id, registry, herdr, reporter)
        _launch_target(record, selection, agent, scope, registry, herdr, reporter)


def _choose_destination(config, scope, repository, registry, selector, current=None, initial=None,
                        *, profiles_home=None):
    agents = resolve_picker_harnesses(config.configured_agents, config.default_agent,
                                      None, config.auto_detect_agents)
    preferred = initial or config.default_agent
    initial = preferred if preferred in agents else agents[0]
    picker = selector if selector is not None else WorkstreamSelector(
        agents=agents, initial_agent=initial, switch_mode=True, profiles_home=profiles_home,
    )
    rows = [row for row in repository.list_for(scope) if row.name != current]
    try:
        selection = picker.choose(rows, lambda name: repository.name_exists(scope, name))
    except (EOFError, KeyboardInterrupt):
        return None
    if selection.action == "cancel" or selection.workstream_name == current:
        return None
    agent = selection.agent or initial
    saved = (registry.saved_codex_profiles(scope.checkout_root, selection.workstream_name, scope.project_id)
             if agent == "codex" and selection.action == "resume" else None)
    if selector is None:
        selection = picker.prepare_codex_launch(selection, agent, scope.checkout_root, saved)
    if selection.action == "cancel":
        return None
    if selection.codex_profiles is None and saved is not None:
        selection = replace(selection, codex_profiles=saved)
    if agent == "codex":
        require_profiles(selection.codex_profiles)
    return selection, agent, agents


def _start_unassigned_pane(registry, repository, client, workspace_id, pane_id,
                            checkout, config, selector, reporter, profiles_home):
    # This is a new, explicitly selected launch in the focused idle shell.
    # Never infer which finished workstream previously occupied an unowned pane.
    require_idle_pane(client, workspace_id, pane_id, checkout)
    try:
        editor_pane = client.neighbor(pane_id, "left")
    except PluginError as error:
        raise PluginError(
            f"pane {pane_id!r}: expected recorded or unique active managed launch, "
            "or an idle agent pane next to Neovim",
        ) from error
    _require_pane(client.list_panes(workspace_id), editor_pane, checkout)
    processes = client.process_info(editor_pane).get("foreground_processes", [])
    if not isinstance(processes, list) or not any(
        isinstance(process, dict) and process.get("name") == "nvim" for process in processes
    ):
        raise PluginError(f"pane {editor_pane!r}: expected running Neovim to the left of the agent pane")
    scope = resolve_project_scope(resolve_scope(checkout), repository, registry.path.parent)
    choice = _choose_destination(config, scope, repository, registry, selector,
                                 profiles_home=profiles_home)
    if choice is None:
        return
    selection, agent, agents = choice
    _require_target(selection, scope, repository, registry, agents)
    require_executables(agent, client.executable)
    record = LaunchRecord(selection.workstream_name, agent, workspace_id, pane_id,
                           str(checkout), scope.workspace, scope.project,
                           editor_pane_id=editor_pane,
                           herdr_session=registry.session_id, ai_memory_project_id=scope.project_id)
    _launch_target(record, selection, agent, scope, registry, client.executable, reporter)


def _source_scope(record, candidates, checkout: Path) -> ProjectScope:
    if record is not None and record.ai_memory_workspace and record.ai_memory_project:
        return record_scope(record, checkout)
    if len(candidates) == 1 and candidates[0].project_name:
        source = candidates[0]
        project_id = source.project_id if source.active_run and source.active_run.scope_by_id else None
        return ProjectScope(source.workspace_name, source.project_name, checkout, project_id)
    resolved = resolve_scope(checkout)
    if record is None:
        return resolved
    return ProjectScope(record.ai_memory_workspace or resolved.workspace,
                        record.ai_memory_project or resolved.project, checkout, record.ai_memory_project_id)


def _require_target(selection: Selection, scope: ProjectScope, repository,
                     registry: LaunchRegistry, agents: tuple[str, ...]) -> None:
    if selection.action not in {"new", "resume"} or selection.worktree_branch is not None:
        raise PluginError(f"selection {selection.action!r}: expected new or resume in the same pane")
    if selection.checkout_root not in {None, scope.checkout_root}:
        raise PluginError(f"target checkout {selection.checkout_root}: expected {scope.checkout_root}")
    if selection.agent is not None and selection.agent not in agents:
        raise PluginError(f"target agent {selection.agent!r}: expected one of {agents!r}")
    name = selection.workstream_name or ""
    error = validate_new_name(name, lambda _: False)
    if error is not None:
        raise PluginError(error)
    rows = [row for row in repository.list_for(scope) if row.name == name]
    if selection.action == "new" and rows:
        raise PluginError(f"duplicate name {name!r}: expected a new name in this checkout")
    if selection.action == "resume" and len(rows) != 1:
        raise PluginError(f"workstream {name!r}: expected exactly one destination in this checkout")
    if any(row.active for row in rows):
        raise PluginError(f"workstream {name!r}: run is already active; choose an inactive destination")
    target = registry.find(scope.checkout_root, name, scope.project_id)
    if target is not None:
        raise PluginError(
            f"workstream {name!r}: already owns pane {target.pane_id!r} in workspace "
            f"{target.workspace_id!r}; choose an unassigned destination",
        )


def _launch_target(record, selection, agent, scope, registry, herdr, reporter) -> None:
    target = replace(record, workstream_name=selection.workstream_name, agent=agent,
                     ai_memory_workspace=scope.workspace, ai_memory_project=scope.project,
                     ai_memory_project_id=scope.project_id, codex_profiles=selection.codex_profiles,
                     codex_resume_id=None)
    previous = record if record.workstream_name != target.workstream_name else None
    if selection.action == "resume":
        resume_in_pane(target, agent, selection.fresh, registry, herdr, reporter, replacing=previous)
    else:
        client = HerdrClient(herdr, session=registry.session)
        checkout = require_idle_launch(target, registry, client)
        if checkout is not None:
            target = replace(target, git_repository_id=checkout.repository_id)
        command = build_agent_command("new", target.workstream_name, agent,
                                       workspace=scope.workspace, project=scope.project,
                                       project_id=scope.project_id,
                                       linked_worktree=bool(checkout and checkout.linked),
                                       codex_profiles=target.codex_profiles)
        client.run(target.pane_id, command)
        registry.save(target, replacing=previous)
        report_launch(client, target, previous_profiles=record.codex_profiles)
