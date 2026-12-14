"""Restart one plugin-managed AI agent inside its current Herdr pane."""

import os
import sys
from pathlib import Path

from .codex_profiles import interactive_profiles
from .config import load_config
from .confirmation import confirm, read_confirmation_key, wait_for_enter
from .database import WorkstreamRepository
from .diagnostics import record_failure
from .errors import PluginError
from .locking import file_lock
from .pane_actions import (
    action_context,
    confirmation_context,
    finalize_active_run,
    herdr_executable,
    open_source_popup,
    record_candidates,
    resume_in_pane,
    workspace_record,
)
from .registry import LaunchRegistry
from .sessions import checkout_lock_path, session_context


def open_restart_confirmation(environment: dict[str, str] | None = None) -> int:
    """Open confirmation for action context; example: ``open_restart_confirmation(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        context = action_context(env)
        _require_enabled(env)
        open_source_popup(env, "restart-fresh-confirm", *context)
        return 0
    except (PluginError, OSError) as error:
        record_failure(env, "open_restart_fresh", error)
        print(f"herdr-ai-memory: restart Fresh not started: {error}", file=sys.stderr)
        return 1


def confirm_restart_fresh(environment: dict[str, str] | None = None,
                          reader=read_confirmation_key, reporter=print, waiter=wait_for_enter) -> int:
    """Confirm and restart current run; example: ``confirm_restart_fresh(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    if not confirm("Restart AI Agent Fresh? [y/N] ", reader):
        return 0
    try:
        _restart_confirmed_run(env, reporter, reader)
        return 0
    except (PluginError, OSError) as error:
        record_failure(env, "restart_fresh", error)
        reporter(f"Restart AI Agent Fresh failed: {error}")
        waiter("Press Enter to close…")
        return 1


def _require_enabled(environment: dict[str, str]) -> None:
    config_path = Path(environment.get("HERDR_PLUGIN_CONFIG_DIR", "")) / "config.toml"
    if load_config(config_path).restart_fresh_action_enabled:
        return
    raise PluginError("restart_fresh_action.enabled false: expected true")


def _restart_confirmed_run(environment: dict[str, str], reporter, reader) -> None:
    workspace_id, _, pane_id, checkout = confirmation_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    if not config.restart_fresh_action_enabled:
        raise PluginError("restart_fresh_action.enabled false: expected true")
    herdr = herdr_executable(environment)
    registry = LaunchRegistry(config_path.parent / "launches.json", session_context(herdr, environment))
    with file_lock(checkout_lock_path(config_path.parent, checkout)):
        _restart_locked(registry, workspace_id, pane_id, checkout, config, herdr, reporter, reader)


def _restart_locked(registry, workspace_id, pane_id, checkout, config, herdr, reporter, reader) -> None:
    record = workspace_record(registry, workspace_id, pane_id, checkout)
    profiles = None
    if record is not None and record.agent == "codex" and record.codex_profiles is not None:
        profiles = interactive_profiles(record.codex_profiles, checkout, reader)
        if profiles is None:
            return
    repository = WorkstreamRepository(config.database_path)
    active_runs = repository.active_for_checkout(checkout)
    if not record_candidates(record, active_runs) and record is not None:
        reporter("Run already terminated; starting a Fresh session…")
    else:
        record = finalize_active_run(record, active_runs, checkout, config.database_path,
                                     workspace_id, pane_id, registry, herdr, reporter)
    resume_in_pane(record, record.agent, True, registry, herdr, or_new=True, profiles=profiles)
