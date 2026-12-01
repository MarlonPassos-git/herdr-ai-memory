"""Shared context and certified handoff for pane-scoped agent actions."""

from collections.abc import Callable
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess

from .ai_memory_api import AiMemoryRunClient
from .codex_profiles import require_profiles
from .commands import HerdrClient, build_agent_command, report_launch
from .errors import PluginError
from .lifecycle import RunTerminator
from .models import CodexProfiles, Workstream
from .processes import ProcfsInspector, parse_local_lease_pid
from .registry import LaunchRecord, LaunchRegistry
from .sessions import session_context
from .scope import resolve_checkout_root
from .worktrees import GitCheckout, require_checkout
from .pane_readiness import SHELL_READY_ATTEMPTS, _is_idle_shell, _require_pane, require_idle_pane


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
    workstream = (_recorded_workstream(record, candidates) if record is not None
                  else _active_workspace_workstream(candidates, workspace_id, checkout,
                                                    client, procfs))
    terminator = _run_terminator(client, procfs, database_path, registry, reporter)
    recovered = terminator.terminate(workstream, checkout, workspace_id, retain_launch=True)
    if recovered is None:
        raise PluginError(f"pane {pane_id!r}: expected recoverable managed launch")
    reporter("Waiting for the agent pane to return to its shell…")
    require_idle_launch(recovered, registry, client, idle_attempts=SHELL_READY_ATTEMPTS)
    return recovered


def selectable_workstreams(record: LaunchRecord, runner=subprocess.run,
                           executable: str = "ai-memory") -> frozenset[str]:
    """List names ``--workstream`` can select in the recorded checkout today.

    Names are keyed by AI Memory's repository identity, so a workstream created
    before a remote/branch change may disappear from this listing.

    Usage example: ``selectable_workstreams(record)``.
    """
    arguments = [executable, "workstreams", "--limit", "100", "--json"]
    if record.ai_memory_workspace is not None:
        arguments.extend(["--workspace", record.ai_memory_workspace])
    if record.ai_memory_project_id is not None:
        arguments.append(f"--project-id={record.ai_memory_project_id}")
    elif record.ai_memory_project is not None:
        arguments.extend(["--project", record.ai_memory_project])
    try:
        result = runner(arguments, cwd=record.checkout_root, check=False,
                        capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PluginError(f"ai-memory workstreams {record.checkout_root}: expected listing: {error}") from error
    if result.returncode != 0:
        raise PluginError(
            f"ai-memory workstreams exit {result.returncode}: expected successful listing: "
            f"{result.stderr.strip()}",
        )
    try:
        rows = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise PluginError(f"ai-memory workstreams output {result.stdout!r}: expected JSON array") from error
    if not isinstance(rows, list):
        raise PluginError(f"ai-memory workstreams output {rows!r}: expected JSON array")
    names: set[str] = set()
    for row in rows:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name:
            raise PluginError(f"ai-memory workstream row {row!r}: expected non-empty name")
        names.add(name)
    return frozenset(names)


def resume_command(record: LaunchRecord, agent: str, fresh: bool,
                   *, linked_worktree: bool = False) -> tuple[str, bool]:
    """Build the launch command, recreating a workstream lost to identity drift.

    AI Memory scopes named workstreams to the repository/worktree fingerprint.
    When the recorded name is no longer selectable (for example, the agent added
    an ``origin`` remote in a previous session), ``--workstream`` fails with 404
    and the agent is not started; ``--new`` re-establishes the name under the
    current identity instead.

    Usage example: ``resume_command(record, "codex", True)``.
    """
    if record.codex_resume_id is not None or record.workstream_name in selectable_workstreams(record):
        return build_agent_command("resume", record.workstream_name, agent, fresh,
                                   record.ai_memory_workspace, record.ai_memory_project,
                                   record.ai_memory_project_id, linked_worktree=linked_worktree,
                                   codex_profiles=record.codex_profiles,
                                   codex_resume_id=record.codex_resume_id), False
    return build_agent_command("new", record.workstream_name, agent, fresh,
                               record.ai_memory_workspace, record.ai_memory_project,
                               record.ai_memory_project_id, linked_worktree=linked_worktree,
                               codex_profiles=record.codex_profiles), True


def resume_in_pane(record: LaunchRecord, agent: str, fresh: bool,
                   registry: LaunchRegistry, herdr: str,
                   reporter: Callable[[str], None] = print, *,
                   profiles: CodexProfiles | None = None, codex_resume_id: str | None = None,
                   shell_pid: int | None = None, replacing: LaunchRecord | None = None,
                   verify_started: Callable[[LaunchRecord, HerdrClient], None] | None = None) -> LaunchRecord:
    """Resume one workstream with a chosen harness in its recorded pane.

    Usage example: ``resume_in_pane(record, "claude", False, registry, "herdr")``.
    """
    client = HerdrClient(herdr, session=registry.session)
    replacement = replace(record, agent=agent, codex_resume_id=codex_resume_id,
                          codex_profiles=record.codex_profiles if profiles is None else profiles)
    if agent == "codex":
        require_profiles(replacement.codex_profiles)
    checkout = require_idle_launch(record, registry, client, idle_attempts=SHELL_READY_ATTEMPTS,
                                   shell_pid=shell_pid)
    linked_worktree = bool(checkout and checkout.linked)
    if checkout is not None and record.git_repository_id is None:
        replacement = replace(replacement, git_repository_id=checkout.repository_id)
    try:
        command, recreated = resume_command(replacement, agent, fresh, linked_worktree=linked_worktree)
    except PluginError as error:
        if record.ai_memory_project_id is not None or codex_resume_id is not None:
            raise
        reporter(
            f"Could not confirm '{record.workstream_name}' in the checkout "
            f"({error}); relaunching with --workstream…",
        )
        command, recreated = build_agent_command("resume", record.workstream_name, agent,
                                                 fresh, record.ai_memory_workspace,
                                                 record.ai_memory_project,
                                                 record.ai_memory_project_id,
                                                 linked_worktree=linked_worktree,
                                                 codex_profiles=replacement.codex_profiles), False
    if recreated:
        reporter(
            f"Workstream '{record.workstream_name}' left the scope of this checkout "
            "(repository identity changed); recreating with --new…",
        )
    if replacement.git_repository_id is not None or record.ai_memory_project_id is not None or shell_pid is not None:
        require_idle_launch(replacement, registry, client, shell_pid=shell_pid)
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
    prior = replacing or record
    report_launch(client, replacement, previous_profiles=prior.codex_profiles)
    return replacement


def require_idle_launch(record: LaunchRecord, registry: LaunchRegistry, client: HerdrClient,
                         *, idle_attempts: int = 1, sleeper=None,
                         shell_pid: int | None = None) -> GitCheckout | None:
    """Require an owned idle shell; certified handoffs may wait for prompt hooks."""
    if registry.session and record.herdr_session != registry.session_id:
        raise PluginError("legacy launch: expected live session certification before relaunch")
    root = Path(record.checkout_root)
    checkout = require_checkout(root, record.git_repository_id)
    require_idle_pane(client, record.workspace_id, record.pane_id, root,
                      idle_attempts=idle_attempts, sleeper=sleeper, shell_pid=shell_pid,
                      repository_id=checkout.repository_id if checkout else None)
    return checkout


def _recorded_workstream(record: LaunchRecord, candidates: list[Workstream]) -> Workstream:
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
