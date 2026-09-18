"""Restart one plugin-managed AI agent inside its current Herdr pane."""

import os
from pathlib import Path
import sys

from .config import load_config
from .confirmation import confirm, read_confirmation_key
from .database import WorkstreamRepository
from .errors import PluginError
from .pane_actions import (
    action_context, confirmation_context, finalize_active_run, herdr_executable,
    open_source_popup, resume_in_pane, workspace_record,
)
from .registry import LaunchRegistry


def open_restart_confirmation(environment: dict[str, str] | None = None) -> int:
    """Open confirmation for action context; example: ``open_restart_confirmation(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        context = action_context(env)
        _require_enabled(env)
        open_source_popup(env, "restart-fresh-confirm", *context)
        return 0
    except (PluginError, OSError) as error:
        print(f"herdr-ai-memory: restart Fresh não iniciado: {error}", file=sys.stderr)
        return 1


def confirm_restart_fresh(environment: dict[str, str] | None = None,
                          reader=read_confirmation_key, reporter=print, waiter=input) -> int:
    """Confirm and restart current run; example: ``confirm_restart_fresh(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    if not confirm("Restart AI Agent Fresh? [y/N] ", reader):
        return 0
    try:
        _restart_confirmed_run(env, reporter)
        return 0
    except (PluginError, OSError) as error:
        reporter(f"Restart AI Agent Fresh falhou: {error}")
        waiter("Pressione Enter para fechar…")
        return 1


def _require_enabled(environment: dict[str, str]) -> None:
    config_path = Path(environment.get("HERDR_PLUGIN_CONFIG_DIR", "")) / "config.toml"
    if load_config(config_path).restart_fresh_action_enabled:
        return
    raise PluginError("restart_fresh_action.enabled false: expected true")


def _restart_confirmed_run(environment: dict[str, str], reporter) -> None:
    workspace_id, _, pane_id, checkout = confirmation_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    if not config.restart_fresh_action_enabled:
        raise PluginError("restart_fresh_action.enabled false: expected true")
    registry = LaunchRegistry(config_path.parent / "launches.json")
    record = workspace_record(registry, workspace_id, pane_id, checkout)
    repository = WorkstreamRepository(config.database_path)
    herdr = herdr_executable(environment)
    active_runs = repository.active_for_checkout(checkout)
    if not active_runs and record is not None:
        registry.remove(checkout, record.workstream_name)
        reporter("Execução já encerrada; iniciando sessão Fresh…")
    else:
        record = finalize_active_run(record, active_runs, checkout, config.database_path,
                                     workspace_id, pane_id, registry, herdr, reporter)
    resume_in_pane(record, record.agent, True, registry, herdr, reporter)
