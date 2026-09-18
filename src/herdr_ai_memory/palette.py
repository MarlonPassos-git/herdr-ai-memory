"""Command palette listing the enabled pane commands of this plugin.

Herdr allows a single plugin popup at a time, so the palette runs the chosen
command in-process instead of opening the command's own popup.
"""

from collections.abc import Callable
import os
from pathlib import Path
import subprocess
import sys

from .config import load_config
from .confirmation import read_confirmation_key
from .errors import PluginError
from .models import PluginConfig
from .pane_actions import action_context, open_source_popup
from .preflight import require_runtime_context
from .restart_fresh import confirm_restart_fresh
from .switch_agent import confirm_switch_agent

ENTRYPOINT = "command-palette"
FzfExecutor = Callable[..., subprocess.CompletedProcess[str]]


def open_command_palette(environment: dict[str, str] | None = None) -> int:
    """Open the palette popup; example: ``open_command_palette(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        context = action_context(env)
        open_source_popup(env, ENTRYPOINT, *context)
        return 0
    except (PluginError, OSError) as error:
        print(f"herdr-ai-memory: paleta não iniciada: {error}", file=sys.stderr)
        return 1


def run_command_palette(environment: dict[str, str] | None = None,
                        chooser: Callable[[tuple[tuple[str, str], ...]], str | None] | None = None,
                        reader=read_confirmation_key, reporter=print, waiter=input) -> int:
    """List enabled commands and run the chosen one in this popup.

    Usage example: ``run_command_palette(os.environ)``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    choose = choose_palette_command if chooser is None else chooser
    try:
        return _run_palette(env, choose, reader, reporter, waiter)
    except (PluginError, OSError) as error:
        reporter(f"Paleta de comandos falhou: {error}")
        waiter("Pressione Enter para fechar…")
        return 1


def enabled_commands(config: PluginConfig) -> tuple[tuple[str, str], ...]:
    """Return enabled command id/title pairs; example: ``enabled_commands(config)``."""
    commands: list[tuple[str, str]] = []
    if config.restart_fresh_action_enabled:
        commands.append(("restart-fresh-confirm", "Restart AI Agent Fresh"))
    if config.switch_agent_action_enabled:
        commands.append(("switch-agent-confirm", "Trocar agente"))
    return tuple(commands)


def choose_palette_command(commands: tuple[tuple[str, str], ...],
                           executor: FzfExecutor = subprocess.run) -> str | None:
    """Pick one enabled command with fzf; example: ``choose_palette_command(commands)``."""
    lines = [f"{command_id}\t{title}" for command_id, title in commands]
    output = _invoke_fzf(executor, palette_fzf_arguments(), lines)
    if not output:
        return None
    selected = output[0].split("\t", 1)[0]
    if selected not in {command_id for command_id, _ in commands}:
        raise PluginError(f"selected command {selected!r}: expected one of {[item[0] for item in commands]!r}")
    return selected


def palette_fzf_arguments() -> list[str]:
    """Return palette keyboard contract; example: ``palette_fzf_arguments()``."""
    return [
        "fzf", "--ansi", "--disabled", "--delimiter=\t", "--with-nth=2..",
        "--prompt=Comandos> ", "--header=Comandos do AI Memory · Enter executa · q cancela",
        "--bind=j:down,k:up,q:abort", "--bind=start:pos(1)",
    ]


def _run_palette(environment: dict[str, str], chooser, reader, reporter, waiter) -> int:
    require_runtime_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    commands = enabled_commands(load_config(config_path))
    if not commands:
        reporter("Nenhum comando de pane habilitado.")
        return 0
    target = chooser(commands)
    if target is None:
        return 0
    return _dispatch_command(environment, target, reader, reporter, waiter)


def _dispatch_command(environment: dict[str, str], command_id: str,
                      reader, reporter, waiter) -> int:
    if command_id == "restart-fresh-confirm":
        return confirm_restart_fresh(environment, reader, reporter, waiter)
    if command_id == "switch-agent-confirm":
        return confirm_switch_agent(environment, reader=reader, reporter=reporter, waiter=waiter)
    raise PluginError(f"command {command_id!r}: expected known palette entrypoint")


def _invoke_fzf(executor: FzfExecutor, arguments: list[str], lines: list[str]) -> list[str]:
    result = executor(
        arguments, input="\n".join(lines) + "\n", check=False, capture_output=True, text=True,
    )
    if result.returncode not in {0, 1, 130}:
        raise PluginError(f"fzf exit {result.returncode}: expected selection or cancel")
    return result.stdout.rstrip("\n").splitlines()
