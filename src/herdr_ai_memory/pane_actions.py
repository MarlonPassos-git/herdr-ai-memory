"""Shared context and certified handoff for pane-scoped agent actions."""

import json
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import cast

from .ai_memory_api import AiMemoryRunClient
from .codex_profiles import require_profiles
from .commands import HerdrClient, build_agent_command, report_launch
from .errors import PluginError
from .lifecycle import RunTerminator
from .models import CodexProfiles, Workstream
from .pane_readiness import (
    SHELL_READY_ATTEMPTS,
    require_idle_pane,
)
from .processes import ProcfsInspector, parse_local_lease_pid
from .registry import LaunchRecord, LaunchRegistry
from .scope import resolve_checkout_root
from .sessions import session_context
from .worktrees import GitCheckout, require_checkout


def action_context(environment: dict[str, str]) -> tuple[str, str, str, str]:
    """Read focused pane context supplied by a Herdr pane Action.

    Usage example: ``action_context(dict(os.environ))``.
    """
    workspace_id = environment.get("HERDR_WORKSPACE_ID", "")
    tab_id = environment.get("HERDR_TAB_ID", "")
    pane_id = environment.get("HERDR_PANE_ID", "")
    cwd = focused_cwd(environment.get("HERDR_PLUGIN_CONTEXT_JSON", ""))
    values = (workspace_id, tab_id, pane_id, cwd)
    if not all(values):
        raise PluginError(f"action context {values!r}: expected workspace, tab, pane, and cwd")
    return values


def focused_cwd(raw_context: str) -> str:
    """Decode the focused pane cwd from Herdr plugin context JSON.

    Usage example: ``focused_cwd('{"focused_pane_cwd": "/repo"}')``.
    """
    try:
        context = json.loads(raw_context)
    except json.JSONDecodeError as error:
        raise PluginError(f"plugin context {raw_context!r}: expected JSON object") from error
    cwd = context.get("focused_pane_cwd") or context.get("workspace_cwd")
    return cwd if isinstance(cwd, str) else ""


def confirmation_context(environment: dict[str, str]) -> tuple[str, str, str, Path]:
    """Read the original pane context passed into an action popup.

    Usage example: ``confirmation_context(dict(os.environ))``.
    """
    workspace_id = environment.get("HERDR_AI_MEMORY_SOURCE_WORKSPACE", "")
    tab_id = environment.get("HERDR_AI_MEMORY_SOURCE_TAB", "")
    pane_id = environment.get("HERDR_AI_MEMORY_SOURCE_PANE", "")
    raw_cwd = environment.get("HERDR_AI_MEMORY_SOURCE_CWD", "")
    if not workspace_id or not tab_id or not pane_id or not raw_cwd:
        found = (workspace_id, tab_id, pane_id, raw_cwd)
        raise PluginError(f"popup context {found!r}: expected workspace, tab, pane, and cwd")
    return workspace_id, tab_id, pane_id, resolve_checkout_root(Path(raw_cwd).resolve(strict=True))


def open_source_popup(environment: dict[str, str], entrypoint: str, workspace_id: str,
                      tab_id: str, pane_id: str, cwd: object) -> None:
    """Open one plugin popup carrying the original pane context.

    Usage example: ``open_source_popup(env, "restart-fresh-confirm", "w1", "t1", "p1", "/repo")``.
    """
    herdr = herdr_executable(environment)
    plugin_id = environment.get("HERDR_PLUGIN_ID", "")
    if not plugin_id:
        raise PluginError(f"plugin id {plugin_id!r}: expected HERDR_PLUGIN_ID in action context")
    arguments = [herdr, "plugin", "pane", "open", "--plugin", plugin_id,
                 "--entrypoint", entrypoint]
    context = (workspace_id, tab_id, pane_id, cwd)
    for name, value in zip(("WORKSPACE", "TAB", "PANE", "CWD"), context, strict=True):
        arguments.extend(["--env", f"HERDR_AI_MEMORY_SOURCE_{name}={value}"])
    session = session_context(herdr, environment)
    result = subprocess.run(arguments, check=False, capture_output=True, text=True,
                            env=session.environment(environment))
    if result.returncode != 0:
        raise PluginError(f"popup {entrypoint!r} {result.stderr.strip()!r}: expected successful open")


def herdr_executable(environment: dict[str, str]) -> str:
    """Resolve the Herdr executable configured for the plugin.

    Usage example: ``herdr_executable(dict(os.environ))``.
    """
    configured = environment.get("HERDR_BIN_PATH")
    if configured:
        return configured
    discovered = shutil.which("herdr")
    return discovered or "herdr"


def workspace_record(registry: LaunchRegistry, workspace_id: str, pane_id: str,
                     checkout: Path) -> LaunchRecord | None:
    """Resolve the plugin launch owning the workspace and checkout.

    Usage example: ``workspace_record(registry, "w1", "p1", Path.cwd())``.
    """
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


def record_candidates(record: LaunchRecord | None,
                      active_runs: list[Workstream]) -> list[Workstream]:
    """Return active runs matching the recorded launch identity.

    Usage example: ``record_candidates(record, active_runs)``.
    """
    if record is None:
        return active_runs
    return [run for run in active_runs if run.name == record.workstream_name and (
        record.ai_memory_workspace is None or run.workspace_name == record.ai_memory_workspace)
        and (record.ai_memory_project_id is None or run.project_id == record.ai_memory_project_id)]


def finalize_active_run(record: LaunchRecord | None, active_runs: list[Workstream],
                        checkout: Path, database_path: Path, workspace_id: str,
                        pane_id: str, registry: LaunchRegistry, herdr: str,
                        reporter) -> LaunchRecord:
    """Terminate one certified active run and return its recovered launch.

    Usage example: ``finalize_active_run(record, runs, root, db, "w1", "p1", registry, "herdr")``.
    """
    candidates = record_candidates(record, active_runs)
    client, procfs = HerdrClient(herdr, session=registry.session), ProcfsInspector()
    workstream = (_recorded_workstream(candidates) if record is not None
                  else _active_workspace_workstream(candidates, workspace_id, checkout,
                                                    client, procfs))
    terminator = _run_terminator(client, procfs, database_path, registry, reporter)
    recovered = terminator.terminate(workstream, checkout, workspace_id, retain_launch=True)
    if recovered is None:
        raise PluginError(f"pane {pane_id!r}: expected recoverable managed launch")
    reporter("Waiting for the agent pane to return to its shell…")
    require_idle_launch(recovered, registry, client, idle_attempts=SHELL_READY_ATTEMPTS)
    return recovered


def resume_in_pane(record: LaunchRecord, agent: str, fresh: bool,
                   registry: LaunchRegistry, herdr: str,
                   *, or_new: bool = False,
                   profiles: CodexProfiles | None = None, codex_resume_id: str | None = None,
                   shell_pid: int | None = None, replacing: LaunchRecord | None = None,
                   verify_started: Callable[[LaunchRecord, HerdrClient], None] | None = None) -> LaunchRecord:
    """Resume one workstream with a chosen harness in its recorded pane.

    Permit recreation only for callers that opt in and have a recorded project scope.
    Usage example: ``resume_in_pane(record, "claude", False, registry, "herdr")``.
    """
    client = HerdrClient(herdr, session=registry.session)
    replacement = cast(LaunchRecord, replace(
        record, agent=agent, codex_resume_id=codex_resume_id,
        codex_profiles=record.codex_profiles if profiles is None else profiles,
    ))
    if agent == "codex":
        require_profiles(replacement.codex_profiles)
    checkout, shell_pid = require_idle_launch(record, registry, client, idle_attempts=SHELL_READY_ATTEMPTS,
                                              shell_pid=shell_pid)
    linked_worktree = bool(checkout and checkout.linked)
    if checkout is not None and record.git_repository_id is None:
        replacement = cast(LaunchRecord, replace(replacement, git_repository_id=checkout.repository_id))
    scoped = record.ai_memory_workspace is not None and (
        record.ai_memory_project is not None or record.ai_memory_project_id is not None
    )
    command = build_agent_command(
        "resume", record.workstream_name, agent, fresh, record.ai_memory_workspace,
        record.ai_memory_project, record.ai_memory_project_id, linked_worktree=linked_worktree,
        codex_profiles=replacement.codex_profiles, codex_resume_id=codex_resume_id,
        or_new=or_new and scoped,
    )
    require_idle_launch(replacement, registry, client, idle_attempts=SHELL_READY_ATTEMPTS, shell_pid=shell_pid)
    _submit_relaunch(client, registry, record, replacement, command, shell_pid, replacing, verify_started)
    prior = replacing or record
    report_launch(client, replacement, previous_profiles=prior.codex_profiles)
    return replacement


def _submit_relaunch(client, registry, record, replacement, command, shell_pid, replacing, verify_started):
    if verify_started is not None:
        registry.save(replacement)
    try:
        client.run(record.pane_id, command)
        if verify_started is not None:
            verify_started(replacement, client)
    except (PluginError, OSError):
        if verify_started is not None:
            # An idle shell can retry with the old selection. If the new
            # wrapper is still live, keep its exact argv provenance.
            try:
                require_idle_launch(record, registry, client, shell_pid=shell_pid)
            except PluginError:
                pass
            else:
                registry.save(record)
        raise
    if verify_started is None:
        if replacing is None:
            registry.save(replacement)
        else:
            registry.save(replacement, replacing=replacing)


def require_idle_launch(record: LaunchRecord, registry: LaunchRegistry, client: HerdrClient,
                         *, idle_attempts: int = 1, sleeper=None,
                         shell_pid: int | None = None) -> tuple[GitCheckout | None, int]:
    """Return the Git checkout, if any, and the PID of the launch's certified idle shell."""
    if registry.session and record.herdr_session != registry.session_id:
        raise PluginError("legacy launch: expected live session certification before relaunch")
    root = Path(record.checkout_root)
    checkout = require_checkout(root, record.git_repository_id)
    idle_shell = require_idle_pane(client, record.workspace_id, record.pane_id, root,
                                  idle_attempts=idle_attempts, sleeper=sleeper, shell_pid=shell_pid,
                                  repository_id=checkout.repository_id if checkout else None)
    return checkout, idle_shell


def _recorded_workstream(candidates: list[Workstream]) -> Workstream:
    if len(candidates) != 1:
        names = [(run.workspace_name, run.name) for run in candidates]
        raise PluginError(f"recorded managed runs {names!r}: expected exactly one active identity")
    return candidates[0]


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
        hint = ("; no launch record to resume. Focus the idle agent pane and choose "
                "Switch workstream from prefix+m") if not matches else ""
        raise PluginError(
            f"workspace managed runs {identities!r}: expected exactly one certified agent run{hint}",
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
