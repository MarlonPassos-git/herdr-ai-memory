"""Fail-closed lifecycle orchestration for plugin-owned managed runs."""

import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import cast

from .agents import HARNESS_EXECUTABLES
from .ai_memory_api import AiMemoryRunClient
from .codex_profiles import codex_home, prepare_profiles
from .codex_sessions import has_codex_session
from .commands import codex_arguments
from .errors import PluginError
from .models import (
    ActiveRunIdentity,
    CodexProfiles,
    Workstream,
    is_codex_session_id,
    is_installed_codex_profile,
)
from .pane_readiness import _is_idle_shell, _require_pane
from .processes import (
    FORCED_SIGNAL,
    GRACEFUL_SIGNAL,
    ProcessSnapshot,
    ProcfsInspector,
    parse_local_lease_pid,
)
from .registry import LaunchRecord, LaunchRegistry
from .scope import project_contains_workstream
from .worktrees import require_checkout

GRACEFUL_EXIT_ATTEMPTS = 150
ESCALATED_EXIT_ATTEMPTS = 20


class RunTerminator:
    """Terminate one verified run and release it through AI Memory.

    Usage example: ``RunTerminator(herdr, procfs, api, registry).terminate(row, root, "w1")``.
    """

    def __init__(self, herdr, procfs: ProcfsInspector, api: AiMemoryRunClient, registry: LaunchRegistry,
                 sleeper: Callable[[float], None] = time.sleep, reporter: Callable[[str], None] = print,
                 project_verifier: Callable[[str, str, str, Path], bool] = project_contains_workstream):
        self.herdr = herdr
        self.procfs = procfs
        self.api = api
        self.registry = registry
        self.sleeper = sleeper
        self.reporter = reporter
        self.project_verifier = project_verifier

    def terminate(self, workstream: Workstream, checkout: Path,
                  workspace_id: str, *, retain_launch: bool = False) -> LaunchRecord | None:
        """Terminate only a run whose launch and live identity both verify.

        Keep certified pane provenance when a caller intends to relaunch, so
        a failed command submission can be retried without guessing ownership.
        Usage example: ``terminator.terminate(row, Path.cwd(), "w1")``.
        """
        identity = _require_active_identity(workstream)
        _verify_checkout_ownership(identity, checkout)
        wrapper_pid = parse_local_lease_pid(identity.lease_owner)
        snapshot = self.procfs.snapshot(wrapper_pid)
        record = self._resolve_record(workstream, checkout, workspace_id, identity, snapshot)
        endpoint, token = None, None
        if retain_launch and record is not None:
            require_checkout(Path(record.checkout_root), record.git_repository_id)
        if snapshot is not None and record is not None:
            live, legacy_profile = self._live_launch(identity, record, snapshot)
            endpoint, token = self._terminate_process(
                identity, live, snapshot, allow_orphan=live is record, legacy_profile=legacy_profile,
            )
            if legacy_profile:
                # The old wrapper has exited. Retries now use the canonical profile command.
                record = replace(record, codex_profiles=live.codex_profiles)
                self.registry.save(record)
        else:
            self.reporter("Process missing; releasing stale lease…")
        self.api.cancel(identity, endpoint, token)
        self._finish_termination(workstream, checkout, record, snapshot, retain_launch)
        self.reporter("Run terminated.")
        return record

    def _finish_termination(self, workstream, checkout, record, snapshot, retain_launch):
        if not retain_launch:
            self.registry.remove(checkout, workstream.name, record.ai_memory_project_id if record else None)
            if snapshot is not None and record is not None and not _has_profile(record):
                self.herdr.report_workstream(record.pane_id, None)
        if record is not None and _has_profile(record) and (snapshot is not None or self._has_idle_pane(record)):
            label = record.workstream_name if retain_launch else None
            self.herdr.report_workstream(record.pane_id, label, profiles=CodexProfiles())

    def _has_idle_pane(self, record: LaunchRecord) -> bool:
        """Check the pane still exists before updating metadata for a stale lease."""
        try:
            _require_pane(self.herdr.list_panes(record.workspace_id), record.pane_id, Path(record.checkout_root))
            return _is_idle_shell(self.herdr.process_info(record.pane_id))
        except (PluginError, OSError):
            return False

    def _resolve_record(self, workstream: Workstream, checkout: Path, workspace_id: str,
                        identity: ActiveRunIdentity,
                        wrapper: ProcessSnapshot | None) -> LaunchRecord | None:
        record = self.registry.find(checkout, workstream.name, workstream.project_id)
        if record is None and wrapper is None:
            return None
        if record is None:
            return self._recover_record(workstream, checkout, workspace_id, identity, wrapper)
        self._verify_record(record, workstream, checkout, workspace_id)
        if self.registry.session and record.herdr_session is None:
            if wrapper is None:
                raise PluginError("legacy launch: cannot certify its Herdr session without a live process")
            record = self.certify_legacy(record, workstream, wrapper)
        return record

    def certify_legacy(self, record: LaunchRecord, workstream: Workstream,
                       wrapper: ProcessSnapshot) -> LaunchRecord:
        """Migrate provenance after full live run/pane/session certification, without signals."""
        identity = _require_active_identity(workstream)
        self._verify_record(record, workstream, Path(record.checkout_root), record.workspace_id)
        _verify_checkout_ownership(identity, Path(record.checkout_root))
        if wrapper.pid != parse_local_lease_pid(identity.lease_owner):
            raise PluginError("legacy launch: expected the lease owner's live process")
        candidate = cast(LaunchRecord, replace(record, herdr_session=self.registry.session_id))
        self._certify(identity, candidate, wrapper)
        return self.registry.claim_legacy(record)

    def certify_live(self, record: LaunchRecord, workstream: Workstream) -> LaunchRecord:
        """Return the certified live launch, including recovered options, without side effects."""
        identity = _require_active_identity(workstream)
        checkout = Path(record.checkout_root)
        self._verify_record(record, workstream, checkout, record.workspace_id)
        _verify_checkout_ownership(identity, checkout)
        if record.herdr_session != self.registry.session_id:
            raise PluginError("live launch: expected certified Herdr session")
        wrapper = self.procfs.snapshot(parse_local_lease_pid(identity.lease_owner))
        if wrapper is None:
            raise PluginError("live launch: expected the lease owner's running process")
        live, legacy_profile = self._live_launch(identity, record, wrapper)
        self._certify(identity, live, wrapper, legacy_profile=legacy_profile)
        return live

    def _live_launch(self, identity: ActiveRunIdentity, record: LaunchRecord,
                     wrapper: ProcessSnapshot) -> tuple[LaunchRecord, bool]:
        if (record.agent != "codex" or identity.agent != "codex" or not record.herdr_session
                or record.herdr_session != self.registry.session_id):
            return record, False
        # The registry may predate the resume field. Trust only the active lease's ID.
        resume_id = identity.native_session_id
        argv = wrapper.argv
        if (record.codex_resume_id is None and is_codex_session_id(resume_id)
                and ("codex", "resume", resume_id) in zip(argv, argv[1:], argv[2:])):
            record = replace(record, codex_resume_id=resume_id)
        if record.codex_profiles is not None or argv[-2:-1] != ("--profile",):
            return record, False
        # Older pane launches could specify an installed profile without pinning
        # CODEX_HOME. Bind it to the operator's catalog and the lease's rollout.
        name = argv[-1]
        home = codex_home()
        if (not is_installed_codex_profile(name)
                or (record.codex_resume_id is not None and record.codex_resume_id != resume_id)
                or not _uses_codex_home(wrapper, str(home))
                or not has_codex_session(home, Path(record.checkout_root), resume_id)):
            raise PluginError("legacy Codex profile: expected the installed profile and active conversation "
                              "in the launch's Codex home", code="wrapper_arguments_mismatch")
        profiles = prepare_profiles(home, (name,), keep_installed_name=True)
        return replace(record, codex_profiles=profiles), True

    def _verify_record(self, record: LaunchRecord, workstream: Workstream,
                       checkout: Path, workspace_id: str) -> None:
        expected = (workspace_id, workstream.latest_agent, str(checkout))
        actual = (record.workspace_id, record.agent, record.checkout_root)
        if actual != expected:
            raise PluginError(f"launch ownership {actual!r}: expected workspace, agent, checkout {expected!r}")
        if self.registry.session and record.herdr_session not in {None, self.registry.session_id}:
            raise PluginError("launch ownership: expected current Herdr session")
        if record.ai_memory_workspace and record.ai_memory_workspace != workstream.workspace_name:
            raise PluginError(f"launch AI Memory workspace {record.ai_memory_workspace!r}: "
                              f"expected {workstream.workspace_name!r}")
        if record.ai_memory_project_id is not None and record.ai_memory_project_id != workstream.project_id:
            raise PluginError(f"launch project ID {record.ai_memory_project_id!r}: expected {workstream.project_id!r}")

    def _recover_record(self, workstream: Workstream, checkout: Path, workspace_id: str,
                        identity: ActiveRunIdentity, wrapper: ProcessSnapshot) -> LaunchRecord:
        pane = self._recovery_pane(workspace_id, wrapper)
        record = LaunchRecord(workstream.name, identity.agent, workspace_id,
                              pane["pane_id"], str(checkout), workstream.workspace_name,
                              herdr_session=self.registry.session_id)
        id_arguments = [value.partition("=")[2] for value in wrapper.argv if value.startswith("--project-id=")]
        if "--project-id" in wrapper.argv:
            index = wrapper.argv.index("--project-id") + 1
            id_arguments.append(wrapper.argv[index] if index < len(wrapper.argv) else "")
        if id_arguments:
            if id_arguments != [workstream.project_id] or not workstream.project_name:
                raise PluginError("project scope: expected the active workstream's exact database project ID")
            record = replace(record, ai_memory_project=workstream.project_name,
                             ai_memory_project_id=workstream.project_id)
        elif "--project" in wrapper.argv:
            record = self._recover_project(record, workstream, wrapper, checkout)
        self._certify(identity, record, wrapper)
        self.registry.save(record)
        return record

    def _recover_project(self, record: LaunchRecord, workstream: Workstream,
                         wrapper: ProcessSnapshot, checkout: Path) -> LaunchRecord:
        index = wrapper.argv.index("--project") + 1
        if index >= len(wrapper.argv) or workstream.project_name is None:
            raise PluginError("project scope: expected database project and ai-memory run arguments")
        project = wrapper.argv[index]
        candidate = cast(LaunchRecord, replace(record, ai_memory_project=project))
        # Verify the entire command before passing any recovered scope to the CLI.
        _verify_wrapper(wrapper, workstream.active_run, candidate)
        if project != workstream.project_name and not self.project_verifier(
            project, workstream.workspace_name, workstream.active_run.workstream_id, checkout,
        ):
            raise PluginError(f"project scope {project!r}: expected active workstream's database project")
        return candidate

    def _recovery_pane(self, workspace_id: str, wrapper: ProcessSnapshot) -> dict:
        current = self._verified_panes(self.herdr.list_panes(workspace_id), wrapper)
        if len(current) == 1:
            return current[0]
        others = [pane for pane in self._verified_panes(self.herdr.list_all_panes(), wrapper)
                  if pane.get("workspace_id") != workspace_id]
        if len(others) == 1 and isinstance(others[0].get("workspace_id"), str):
            owner = others[0]["workspace_id"]
            raise PluginError(
                f"process {wrapper.pid} belongs to workspace {owner!r}; expected current workspace "
                f"{workspace_id!r}; run 'herdr workspace focus {owner}' and reopen picker",
            )
        raise PluginError(
            f"process {wrapper.pid} in workspace {workspace_id!r}: expected exactly one verified pane",
        )

    def _verified_panes(self, panes: list[dict], wrapper: ProcessSnapshot) -> list[dict]:
        return [pane for pane in panes if self._pane_owns_wrapper(pane, wrapper)]

    def _pane_owns_wrapper(self, pane: dict, wrapper: ProcessSnapshot) -> bool:
        pane_id = pane.get("pane_id")
        if not isinstance(pane_id, str) or not pane_id:
            raise PluginError(f"pane id {pane_id!r}: expected non-empty string")
        info = self.herdr.process_info(pane_id)
        shell_pid = info.get("shell_pid")
        same_group = info.get("foreground_process_group_id") == wrapper.process_group
        return isinstance(shell_pid, int) and same_group and self.procfs.descends_from(wrapper.pid, shell_pid)

    def _terminate_process(self, identity: ActiveRunIdentity, record: LaunchRecord,
                           initial: ProcessSnapshot, *, allow_orphan: bool,
                           legacy_profile: bool) -> tuple[str | None, str | None]:
        # Recovered options need the live foreground agent for the initial proof.
        if allow_orphan:
            info = self._certify_wrapper_pane(identity, record, initial)
            if info.get("foreground_process_group_id") != initial.process_group:
                return self._terminate_orphaned_wrapper(identity, record, initial)
        certificate = self._certify(identity, record, initial, legacy_profile=legacy_profile)
        self.reporter("Sending graceful interrupt…")
        self.herdr.interrupt(record.pane_id)
        if self._wait_for_exit(initial.pid, initial.start_ticks, GRACEFUL_EXIT_ATTEMPTS):
            return certificate
        self._signal_verified_wrapper(
            identity, record, initial, GRACEFUL_SIGNAL, "SIGTERM", require_foreground=True,
            legacy_profile=legacy_profile,
        )
        if self._wait_for_exit(initial.pid, initial.start_ticks, ESCALATED_EXIT_ATTEMPTS):
            return certificate
        self._signal_verified_wrapper(
            identity, record, initial, FORCED_SIGNAL, "SIGKILL", require_foreground=True,
            legacy_profile=legacy_profile,
        )
        if not self._wait_for_exit(initial.pid, initial.start_ticks, ESCALATED_EXIT_ATTEMPTS):
            raise PluginError(f"process {initial.pid}: expected exit after SIGKILL")
        return certificate

    def _terminate_orphaned_wrapper(self, identity: ActiveRunIdentity, record: LaunchRecord,
                                    initial: ProcessSnapshot) -> tuple[str | None, str | None]:
        self.reporter("Agent already exited; terminating orphaned wrapper…")
        self.api.finalize_session(identity, record.ai_memory_workspace,
                                  record.ai_memory_project)
        self._signal_verified_wrapper(identity, record, initial, GRACEFUL_SIGNAL, "SIGTERM")
        if not self._wait_for_exit(initial.pid, initial.start_ticks, GRACEFUL_EXIT_ATTEMPTS):
            self._signal_verified_wrapper(identity, record, initial, FORCED_SIGNAL, "SIGKILL")
        if not self._wait_for_exit(initial.pid, initial.start_ticks, ESCALATED_EXIT_ATTEMPTS):
            raise PluginError(f"orphaned process {initial.pid}: expected exit after SIGKILL")
        endpoint = initial.environment.get("AI_MEMORY_SERVER_URL")
        return endpoint, initial.environment.get("AI_MEMORY_AUTH_TOKEN")

    def _certify(self, identity: ActiveRunIdentity, record: LaunchRecord,
                 wrapper: ProcessSnapshot, *, legacy_profile: bool = False) -> tuple[str | None, str | None]:
        info = self._certify_wrapper_pane(identity, record, wrapper, legacy_profile=legacy_profile)
        child = _verified_foreground_child(info, wrapper, identity, self.procfs, record)
        return child.environment.get("AI_MEMORY_HOOK_URL"), wrapper.environment.get("AI_MEMORY_AUTH_TOKEN")

    def _certify_wrapper_pane(self, identity: ActiveRunIdentity, record: LaunchRecord,
                              wrapper: ProcessSnapshot, *, legacy_profile: bool = False) -> dict:
        _verify_wrapper(wrapper, identity, record, legacy_profile=legacy_profile)
        if record.herdr_session:
            socket_path = wrapper.environment.get("HERDR_SOCKET_PATH")
            if not socket_path or str(Path(socket_path).resolve()) != record.herdr_session:
                raise PluginError(f"process {wrapper.pid}: expected launch's certified Herdr socket",
                                  code="herdr_socket_mismatch")
        panes = self.herdr.list_panes(record.workspace_id)
        if not any(pane.get("pane_id") == record.pane_id for pane in panes):
            raise PluginError(f"pane {record.pane_id!r}: expected inside workspace {record.workspace_id!r}",
                              code="pane_workspace_mismatch")
        info = self.herdr.process_info(record.pane_id)
        _verify_wrapper_ancestry(info, wrapper, self.procfs)
        return info

    def _wait_for_exit(self, pid: int, start_ticks: str, attempts: int) -> bool:
        for _ in range(attempts):
            if not self.procfs.is_running(pid, start_ticks):
                return True
            self.sleeper(0.1)
        return False

    def _signal_verified_wrapper(self, identity: ActiveRunIdentity, record: LaunchRecord,
                                 initial: ProcessSnapshot, signal_number: int, label: str,
                                 require_foreground: bool = False, legacy_profile: bool = False) -> None:
        current = self.procfs.snapshot(initial.pid)
        if current is None or current.start_ticks != initial.start_ticks:
            return
        if current.argv != initial.argv:
            raise PluginError(f"process {initial.pid} argv: expected the previously certified command",
                              code="wrapper_arguments_mismatch")
        info = self._certify_wrapper_pane(identity, record, current, legacy_profile=legacy_profile)
        if require_foreground:
            _verify_foreground_wrapper(info, current, self.procfs)
        self.reporter(f"Wrapper persisted; sending {label}…")
        self.procfs.signal_group(current.process_group, signal_number)


def _require_active_identity(workstream: Workstream) -> ActiveRunIdentity:
    if workstream.active_run is None:
        raise PluginError(f"workstream {workstream.name!r}: expected active managed-run identity",
                          code="missing_active_run")
    return workstream.active_run


def _verify_checkout_ownership(identity: ActiveRunIdentity, checkout: Path) -> None:
    if identity.cwd.resolve() == checkout:
        return
    raise PluginError(f"launch ownership checkout {identity.cwd}: expected current checkout {checkout}",
                      code="checkout_mismatch")


def _verify_wrapper(wrapper: ProcessSnapshot, identity: ActiveRunIdentity, record: LaunchRecord,
                    *, legacy_profile: bool = False) -> None:
    if record.ai_memory_project_id is not None and record.ai_memory_project_id != identity.project_id:
        raise PluginError("process project ID: expected the run's exact project", code="project_id_mismatch")
    if record.ai_memory_project_id is not None and not identity.scope_by_id:
        raise PluginError("process project scope: expected an ID-pinned managed run", code="project_scope_mismatch")
    command = wrapper.argv[1:] if wrapper.argv and Path(wrapper.argv[0]).name == "ai-memory" else ()
    profile_home = (record.codex_profiles.home
                    if identity.agent == "codex" and record.codex_profiles else None)
    expected_commands = _permitted_wrapper_commands(record, identity.agent, legacy_profile, profile_home)
    if tuple(command) not in expected_commands:
        raise PluginError(
            f"process {wrapper.pid} argv: "
            f"expected ai-memory run with exact arguments for {record.workstream_name!r}",
            code="wrapper_arguments_mismatch",
        )
    if profile_home and not _uses_codex_home(wrapper, profile_home, allow_implicit=legacy_profile):
        raise PluginError(f"process {wrapper.pid}: expected the launch's Codex home")
    if wrapper.cwd != identity.cwd.resolve() or wrapper.cwd != Path(record.checkout_root):
        raise PluginError(f"process {wrapper.pid} cwd {wrapper.cwd}: expected checkout {record.checkout_root}",
                          code="checkout_mismatch")
    if wrapper.process_group != wrapper.pid:
        raise PluginError(f"process group {wrapper.process_group}: expected wrapper PID {wrapper.pid}")


def _permitted_wrapper_commands(record, agent, legacy_profile, profile_home):
    expected_commands = set() if legacy_profile or record.ai_memory_project_id is not None else {
        ("run", "--new", record.workstream_name, agent),
        ("run", "--workstream", record.workstream_name, agent),
        ("run", "--workstream", record.workstream_name, "--fresh", agent),
    }
    if record.ai_memory_workspace is not None:
        expected_commands.update(_workspace_run_commands(record, agent, named_only=legacy_profile))
    exact_native = bool(profile_home or record.codex_resume_id)
    if record.codex_resume_id:
        expected_commands = {argv for argv in expected_commands
                             if "--workstream" in argv and "--fresh" not in argv}
    native = _native_suffixes(record, agent, legacy_profile, exact_native)
    expected_commands = {(*argv, *suffix) for argv in expected_commands for suffix in native}
    return _commands_with_executable(expected_commands, record, agent, native, legacy_profile, exact_native)


def _native_suffixes(record, agent, legacy_profile, exact_native):
    daemon_modes = (False,)
    if agent == "codex":
        if exact_native:
            git = require_checkout(Path(record.checkout_root), record.git_repository_id)
            daemon_modes = (bool(git and git.linked),)
        else:
            # Keep legacy launches with the linked-worktree workaround certifiable.
            daemon_modes = (False, True)
    native = [codex_arguments(agent, record.codex_profiles, record.codex_resume_id, linked)
              for linked in daemon_modes]
    if legacy_profile:
        native = [(*suffix[:-2], "--profile", suffix[-1]) for suffix in native]
    return native


def _commands_with_executable(expected_commands, record, agent, native, legacy_profile, exact_native):
    executable = HARNESS_EXECUTABLES.get(agent)
    if executable is None:
        return expected_commands
    # Keep legacy launches certifiable, but only accept the canonical
    # executable selected by the plugin; never allow arbitrary paths.
    explicit = {("run", "--executable", executable, *argv[1:]) for argv in expected_commands}
    commands = explicit.copy() if exact_native else expected_commands | explicit
    if legacy_profile:
        return commands
    commands.update(("run", "--require-server", *argv[1:]) for argv in explicit)
    if record.codex_resume_id is None:
        choices = _workspace_run_commands(record, agent, or_new=True)
        commands.update(
            ("run", "--require-server", "--executable", executable, *argv[1:], *suffix)
            for argv in choices for suffix in native
        )
    return commands


def _has_profile(record: LaunchRecord) -> bool:
    return bool(record.agent == "codex" and record.codex_profiles and record.codex_profiles.names)


def _uses_codex_home(process: ProcessSnapshot, home: str, *, allow_implicit: bool = True) -> bool:
    explicit = process.environment.get("CODEX_HOME")
    if explicit is not None or not allow_implicit:
        return explicit == home
    user_home = process.environment.get("HOME")
    return bool(user_home and str(Path(user_home) / ".codex") == home)


def _workspace_run_commands(record: LaunchRecord, agent: str, *, named_only: bool = False,
                            or_new: bool = False) -> set[tuple[str, ...]]:
    if or_new and (record.ai_memory_workspace is None
                   or (record.ai_memory_project_id is None and record.ai_memory_project is None)):
        return set()
    workspace = record.ai_memory_workspace or ""
    scope = ("run", "--workspace", workspace)
    if record.ai_memory_project_id is not None:
        scopes = [(*scope, f"--project-id={record.ai_memory_project_id}"),
                  (*scope, "--project-id", record.ai_memory_project_id)]
    else:
        if record.ai_memory_project is not None:
            scope = (*scope, "--project", record.ai_memory_project)
        scopes = [scope]
    commands = set()
    for prefix in scopes:
        created = (*prefix, "--new", record.workstream_name)
        selected = (*prefix, "--workstream", record.workstream_name)
        if or_new:
            commands.update({(*selected, "--or-new", agent), (*selected, "--or-new", "--fresh", agent)})
            continue
        commands.update({(*created, agent), (*selected, agent), (*selected, "--fresh", agent)})
    if record.ai_memory_project_id is None and not named_only and not or_new:
        commands.update({(*scope, agent), (*scope, agent, "--fresh")})
    return commands


def _verified_foreground_child(info: dict, wrapper: ProcessSnapshot, identity: ActiveRunIdentity,
                               procfs: ProcfsInspector, record: LaunchRecord) -> ProcessSnapshot:
    _verify_foreground_wrapper(info, wrapper, procfs)
    candidates = [_matching_child(value, wrapper, identity, procfs)
                  for value in info.get("foreground_processes", [])]
    matches = [value for value in candidates if value is not None]
    if len(matches) == 1 and not (_has_profile(record) or record.codex_resume_id):
        return matches[0]
    if record.agent == "codex":
        # MCP servers and shell tools inherit the run identity. Require one
        # direct Codex child and prove that every other match belongs to it.
        roots = [child for child in matches if child.parent_pid == wrapper.pid]
        if len(roots) == 1:
            root = roots[0]
            if (_is_codex_command(root.argv)
                    and all(procfs.descends_from(child.pid, root.pid) for child in matches)
                    and _has_expected_codex_profile(root, record, wrapper)):
                return root
        raise PluginError("foreground Codex run: expected one direct agent with the recorded launch options",
                          code="foreground_agent_mismatch")
    raise PluginError(f"foreground run matches {len(matches)}: expected exactly one verified agent",
                      code="foreground_agent_mismatch")


def _is_codex_command(argv: tuple[str, ...]) -> bool:
    if not argv:
        return False
    program = Path(argv[0]).name
    return program == "codex" or (program == "node" and len(argv) > 1
                                  and Path(argv[1]).name in {"codex", "codex.js"})


def _has_expected_codex_profile(child: ProcessSnapshot, record: LaunchRecord, wrapper: ProcessSnapshot) -> bool:
    flags = [index for index, arg in enumerate(child.argv)
             if arg in {"-p", "--profile"} or arg.startswith("--profile=")]
    if not _has_profile(record):
        return not flags
    if wrapper.argv[-2:-1] == ("--profile",):
        child_args = child.argv[2:] if Path(child.argv[0]).name == "node" else child.argv[1:]
        native = codex_arguments("codex", None, record.codex_resume_id, wrapper.argv[-3] == "--no-daemon")
        return (child_args == (*native, "--profile", record.codex_profiles.identifier)
                and _uses_codex_home(child, record.codex_profiles.home))
    return (len(flags) == 1 and child.argv[flags[0]:flags[0] + 2]
            == ("-p", record.codex_profiles.identifier))


def _verify_foreground_wrapper(info: dict, wrapper: ProcessSnapshot,
                               procfs: ProcfsInspector) -> None:
    if info.get("foreground_process_group_id") != wrapper.process_group:
        found_group = info.get("foreground_process_group_id")
        raise PluginError(f"foreground process group {found_group!r}: expected {wrapper.process_group}",
                          code="foreground_group_mismatch")
    _verify_wrapper_ancestry(info, wrapper, procfs)


def _verify_wrapper_ancestry(info: dict, wrapper: ProcessSnapshot,
                             procfs: ProcfsInspector) -> None:
    shell_pid = info.get("shell_pid")
    if not isinstance(shell_pid, int) or not procfs.descends_from(wrapper.pid, shell_pid):
        raise PluginError(f"wrapper process {wrapper.pid}: expected descendant of pane shell {shell_pid!r}",
                          code="pane_shell_mismatch")


def _matching_child(value: dict, wrapper: ProcessSnapshot, identity: ActiveRunIdentity,
                    procfs: ProcfsInspector) -> ProcessSnapshot | None:
    pid = value.get("pid")
    if not isinstance(pid, int) or not procfs.descends_from(pid, wrapper.pid):
        return None
    child = procfs.snapshot(pid)
    if child is None or child.process_group != wrapper.process_group:
        return None
    expected = (identity.run_id, identity.workstream_id)
    actual = (child.environment.get("AI_MEMORY_RUN_ID"), child.environment.get("AI_MEMORY_WORKSTREAM_ID"))
    return child if actual == expected else None
