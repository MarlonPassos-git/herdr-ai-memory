"""Switch the managed AI harness inside its current Herdr pane."""

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .agents import (
    HARNESS_EXECUTABLES,
    canonical_harness,
    harness_label,
    resolve_picker_harnesses,
)
from .codex_profiles import interactive_profiles, require_profiles
from .config import load_config
from .confirmation import confirm, read_confirmation_key, wait_for_enter
from .database import WorkstreamRepository
from .diagnostics import record_failure
from .errors import PluginError
from .locking import file_lock
from .pane_actions import (
    action_context,
    finalize_active_run,
    herdr_executable,
    open_source_popup,
    record_candidates,
    resume_in_pane,
    workspace_record,
)
from .preflight import require_database, require_runtime_context
from .registry import LaunchRegistry
from .sessions import checkout_lock_path, session_context

ENTRYPOINT = "switch-agent-confirm"
FzfExecutor = Callable[..., subprocess.CompletedProcess[str]]


def open_switch_agent(environment: dict[str, str] | None = None) -> int:
    """Open the switch-agent popup; example: ``open_switch_agent(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        context = action_context(env)
        _require_enabled(env)
        open_source_popup(env, ENTRYPOINT, *context)
        return 0
    except (PluginError, OSError) as error:
        record_failure(env, "open_switch_agent", error)
        print(f"herdr-ai-memory: switch agent not started: {error}", file=sys.stderr)
        return 1


def confirm_switch_agent(environment: dict[str, str] | None = None,
                         chooser: Callable[[tuple[str, ...], str | None],
                                           tuple[str, bool] | None] | None = None,
                         reader=read_confirmation_key, reporter=print, waiter=wait_for_enter) -> int:
    """Choose and switch the managed harness; example: ``confirm_switch_agent(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    choose = choose_switch_agent if chooser is None else chooser
    try:
        _switch_confirmed_run(env, choose, reader, reporter)
        return 0
    except (PluginError, OSError) as error:
        record_failure(env, "switch_agent", error)
        reporter(f"Switch agent failed: {error}")
        waiter("Press Enter to close…")
        return 1


def choose_switch_agent(agents: tuple[str, ...], current: str | None,
                        executor: FzfExecutor = subprocess.run) -> tuple[str, bool] | None:
    """Pick one available harness and Fresh state; example: ``choose_switch_agent(("codex",), "codex")``."""
    fresh = False
    position = agents.index(current) + 1 if current in agents else 1
    while True:
        lines = render_switch_agent_rows(agents, current)
        output = _invoke_fzf(executor, switch_agent_fzf_arguments(fresh, position), lines)
        if not output:
            return None
        key = output[0] or "enter"
        if key == "f":
            fresh = not fresh
            continue
        if len(output) < 2:
            return None
        selected = output[1].split("\t", 1)[0]
        if selected not in agents:
            raise PluginError(f"selected agent {selected!r}: expected one of {agents!r}")
        return selected, fresh


def render_switch_agent_rows(agents: tuple[str, ...], current: str | None) -> list[str]:
    """Render agent ids with the current harness marked.

    Usage example: ``render_switch_agent_rows(("codex",), "codex")``.
    """
    return [f"{agent}\t{harness_label(agent)}{' (current)' if agent == current else ''}"
            for agent in agents]


def switch_agent_fzf_arguments(fresh: bool = False, row_position: int = 1) -> list[str]:
    """Return switch-agent keyboard contract; example: ``switch_agent_fzf_arguments()``."""
    fresh_state = "ON — new session" if fresh else "OFF — continue session"
    header = (f"Fresh: {fresh_state} · f toggles · j/k navigate · Enter confirms · q cancels")
    return [
        "fzf", "--ansi", "--disabled", "--delimiter=\t", "--with-nth=2..",
        "--prompt=Switch agent> ", f"--header={header}", "--expect=enter,f",
        "--bind=j:down,k:up,q:abort", f"--bind=start:pos({row_position})",
    ]


def _switch_confirmed_run(environment: dict[str, str], chooser, reader, reporter) -> None:
    pane_id, _, workspace_id, checkout = require_runtime_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    if not config.switch_agent_action_enabled:
        raise PluginError("switch_agent_action.enabled false: expected true")
    require_database(config)
    herdr = herdr_executable(environment)
    registry = LaunchRegistry(config_path.parent / "launches.json", session_context(herdr, environment))
    with file_lock(checkout_lock_path(config_path.parent, checkout)):
        _switch_locked(registry, workspace_id, pane_id, checkout, config, herdr, chooser, reader, reporter)


def _switch_locked(registry, workspace_id, pane_id, checkout, config, herdr, chooser, reader, reporter):
    record = workspace_record(registry, workspace_id, pane_id, checkout)
    repository = WorkstreamRepository(config.database_path)
    active_runs = repository.active_for_checkout(checkout)
    candidates = record_candidates(record, active_runs)
    current = _current_agent(record, candidates)
    available = resolve_picker_harnesses(config.configured_agents, config.default_agent,
                                         None, config.auto_detect_agents)
    choice = chooser(_agent_choices(available, current), current)
    if choice is None:
        return
    target, fresh = choice
    if target == current:
        return
    profiles = None
    if target == "codex" and record is not None:
        profiles = record.codex_profiles
        if profiles is None:
            profiles = registry.saved_codex_profiles(checkout, record.workstream_name, record.ai_memory_project_id)
        if profiles is not None:
            profiles = interactive_profiles(profiles, checkout, reader)
            if profiles is None:
                return
    if candidates:
        prompt = _switch_prompt(record, candidates, current, target, fresh)
        if not confirm(prompt, reader):
            return
    if record is None and not candidates:
        raise PluginError(f"pane {pane_id!r}: expected recorded or certified managed launch")
    if profiles is not None:
        require_profiles(profiles)
    if candidates:
        record = finalize_active_run(record, active_runs, checkout, config.database_path,
                                     workspace_id, pane_id, registry, herdr, reporter)
    resume_in_pane(record, target, fresh, registry, herdr, or_new=True, profiles=profiles)


def _require_enabled(environment: dict[str, str]) -> None:
    config_path = Path(environment.get("HERDR_PLUGIN_CONFIG_DIR", "")) / "config.toml"
    if load_config(config_path).switch_agent_action_enabled:
        return
    raise PluginError("switch_agent_action.enabled false: expected true")


def _current_agent(record, candidates) -> str | None:
    if record is not None:
        return record.agent
    if len(candidates) == 1:
        return candidates[0].latest_agent
    return None


def _agent_choices(available: tuple[str, ...], current: str | None) -> tuple[str, ...]:
    choices = list(available)
    if current is not None and current not in choices and current in HARNESS_EXECUTABLES:
        choices.insert(0, current)
    return tuple(choices)


def _switch_prompt(record, candidates, current: str | None, target: str, fresh: bool) -> str:
    name = record.workstream_name if record is not None else candidates[0].name
    target_label = harness_label(target) + (" Fresh" if fresh else "")
    return f"Terminate run '{name}' ({_agent_label(current)}) and start {target_label}? [y/N] "


def _agent_label(agent: str | None) -> str:
    if agent is None:
        return "no agent"
    try:
        return harness_label(canonical_harness(agent))
    except PluginError:
        return agent


def _invoke_fzf(executor: FzfExecutor, arguments: list[str], lines: list[str]) -> list[str]:
    result = executor(
        arguments, input="\n".join(lines) + "\n", check=False, capture_output=True, text=True,
    )
    if result.returncode not in {0, 1, 130}:
        raise PluginError(f"fzf exit {result.returncode}: expected selection or cancel")
    return result.stdout.rstrip("\n").splitlines()
