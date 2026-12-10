"""Edit a managed Codex pane and resume its exact native conversation."""

import os
import time
from pathlib import Path

from .ai_memory_api import AiMemoryRunClient
from .codex_profiles import codex_home, validate_profiles
from .codex_sessions import has_codex_session
from .commands import HerdrClient
from .config import load_config
from .confirmation import confirm, read_confirmation_key, wait_for_enter
from .database import WorkstreamRepository
from .diagnostics import record_failure
from .errors import PluginError
from .lifecycle import RunTerminator
from .locking import file_lock
from .models import CodexProfiles
from .pane_actions import (
    confirmation_context,
    finalize_active_run,
    herdr_executable,
    record_candidates,
    require_idle_launch,
    resume_in_pane,
    workspace_record,
)
from .pane_readiness import SHELL_READY_ATTEMPTS, _require_pane
from .preflight import require_database, require_executables
from .processes import ProcfsInspector
from .projects import record_scope
from .registry import LaunchRegistry
from .scope import resolve_scope
from .selector import choose_codex_profiles
from .sessions import checkout_lock_path, session_context

ENTRYPOINT = "edit-codex-profiles"


def can_edit_codex_profiles(environment: dict[str, str], config_path: Path) -> bool:
    """Show the palette entry only in the managed Codex pane."""
    source = ("WORKSPACE", "TAB", "PANE", "CWD")
    if not all(environment.get(f"HERDR_AI_MEMORY_SOURCE_{field}") for field in source):
        return False
    workspace_id, _, pane_id, checkout = confirmation_context(environment)
    registry = _registry(environment, config_path, herdr_executable(environment))
    return _codex_record(registry, workspace_id, pane_id, checkout) is not None


def edit_codex_profiles(environment: dict[str, str] | None = None, *,
                        chooser=choose_codex_profiles, reader=read_confirmation_key,
                        reporter=print, waiter=wait_for_enter) -> int:
    """Run the profile editor inside the command palette popup."""
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        _edit(env, chooser, reader, reporter)
    except (PluginError, OSError) as error:
        record_failure(env, "edit_codex_profiles", error)
        reporter(f"Edit Codex profiles failed: {error}")
        waiter("Press Enter to close…")
        return 1
    return 0


def _registry(environment, config_path, herdr):
    return LaunchRegistry(config_path.parent / "launches.json", session_context(herdr, environment))


def _codex_record(registry, workspace_id, pane_id, checkout):
    record = workspace_record(registry, workspace_id, pane_id, checkout)
    if (record is not None and record.agent == "codex" and record.pane_id == pane_id
            and record.herdr_session == registry.session_id):
        return record
    return None


def _edit(environment, chooser, reader, reporter):
    workspace_id, _, pane_id, checkout = confirmation_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    require_database(config)
    herdr = herdr_executable(environment)
    registry = _registry(environment, config_path, herdr)
    repository = WorkstreamRepository(config.database_path)
    with file_lock(checkout_lock_path(config_path.parent, checkout)):
        record = _codex_record(registry, workspace_id, pane_id, checkout)
        if record is None:
            raise PluginError("focused pane: expected a recorded managed Codex launch")
        client = HerdrClient(herdr, session=registry.session)
        terminator = RunTerminator(client, ProcfsInspector(),
                                   AiMemoryRunClient(database_path=config.database_path), registry)
        active = _active_run(repository, record, checkout)
        shell_pid = _shell_pid(client, record, checkout)
        current = _current_profiles(client, registry, terminator, record, active, shell_pid)
        current = current or CodexProfiles()
        home = Path(current.home) if current.home else codex_home(environment)
        profiles = chooser(home, checkout, current)
        if profiles is None:
            return
        if not profiles.names:
            profiles = CodexProfiles(home=current.home)
        if profiles == current:
            return
        require_executables("codex", herdr)
        validate_profiles(profiles, checkout)
        session_id, has_history = _native_session(repository, record, active, checkout)
        can_resume = has_codex_session(home, checkout, session_id)
        fresh = bool((has_history or active) and not can_resume)
        if not _confirm_profile_change(fresh, active, reader):
            return

        _require_same_codex_launch(registry, repository, client, record, active, checkout, shell_pid)
        validate_profiles(profiles, checkout)
        if can_resume and not has_codex_session(home, checkout, session_id):
            raise PluginError("Codex conversation changed during selection; reopen Edit Codex profiles")
        if active:
            record = finalize_active_run(record, [active], checkout, config.database_path,
                                         workspace_id, pane_id, registry, herdr, reporter)
        elif current.names:
            client.report_workstream(pane_id, record.workstream_name, profiles=CodexProfiles())

        resume_id = session_id if can_resume else None
        resume_in_pane(
            record, "codex", fresh, registry, herdr, profiles=profiles,
            codex_resume_id=resume_id, shell_pid=shell_pid,
            verify_started=lambda replacement, _: _verify_started(
                repository, terminator, replacement, checkout, active, resume_id,
            ),
        )


def _current_profiles(client, registry, terminator, record, active, shell_pid):
    if active:
        return terminator.certify_live(record, active).codex_profiles
    try:
        require_idle_launch(record, registry, client, shell_pid=shell_pid,
                            idle_attempts=SHELL_READY_ATTEMPTS)
    except PluginError as error:
        if error.code != "pane_busy":
            raise
        raise PluginError(
            "This pane is busy and has no active AI Memory lease. "
            "Exit the foreground program, then reopen Edit Codex profiles from this pane.",
            code=error.code,
        ) from error
    return record.codex_profiles


def _confirm_profile_change(fresh, active, reader):
    if fresh:
        return confirm("The Codex conversation is unavailable. Apply profiles and start Fresh? [y/N] ", reader)
    if active:
        return confirm("Terminate and sync this run, then resume the same Codex conversation "
                       "with the selected profiles? [y/N] ", reader)
    return True


def _require_same_codex_launch(registry, repository, client, record, active, checkout, shell_pid):
    # The panel or lease can change independently of the plugin's checkout lock.
    if (_codex_record(registry, record.workspace_id, record.pane_id, checkout) != record
            or _active_run(repository, record, checkout) != active
            or _shell_pid(client, record, checkout) != shell_pid):
        raise PluginError("Codex launch changed during selection; reopen Edit Codex profiles")


def _shell_pid(client, record, checkout):
    _require_pane(client.list_panes(record.workspace_id), record.pane_id, checkout)
    pid = client.process_info(record.pane_id).get("shell_pid")
    if not isinstance(pid, int):
        raise PluginError("Codex pane: expected a running shell")
    return pid


def _active_run(repository, record, checkout):
    rows = record_candidates(record, repository.active_for_checkout(checkout))
    if len(rows) > 1:
        raise PluginError("Codex launch: expected at most one active run in this checkout")
    return rows[0] if rows else None


def _native_session(repository, record, active, checkout):
    if active:
        return active.active_run.native_session_id, True
    scope = (record_scope(record, checkout) if record.ai_memory_workspace and record.ai_memory_project
             else resolve_scope(checkout))
    rows = [row for row in repository.list_for(scope) if row.name == record.workstream_name]
    if len(rows) > 1:
        raise PluginError("Codex launch: expected one workstream for this pane")
    if not rows:
        return None, False
    row = rows[0]
    return row.codex_session_id, bool(row.codex_session_id or row.latest_agent == "codex")


def _verify_started(repository, terminator, record, checkout, previous, resume_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        row = _active_run(repository, record, checkout)
        if row and _is_expected_relaunch(terminator, record, row, previous, resume_id):
            return
        time.sleep(0.15)
    raise PluginError("Codex relaunch could not be certified in the recorded pane")


def _is_expected_relaunch(terminator, record, row, previous, resume_id):
    if previous is not None and row.active_run.run_id == previous.active_run.run_id:
        return False
    native = row.active_run.native_session_id
    if resume_id is not None and native != resume_id:
        if native:
            raise PluginError("Codex reported a different conversation after relaunch")
        return False
    try:
        terminator.certify_live(record, row)
    except PluginError:
        # AI Memory acquires its lease before the native child starts.
        return False
    return True
