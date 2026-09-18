"""Command palette listing the enabled pane commands of this plugin."""

from collections.abc import Callable
import os
from pathlib import Path
import subprocess
import sys

from .config import load_config
from .errors import PluginError
from .models import PluginConfig
from .pane_actions import action_context, open_source_popup
from .preflight import require_runtime_context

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
                        reader=input, reporter=print) -> int:
    """List enabled commands and open the chosen entrypoint.

    Usage example: ``run_command_palette(os.environ)``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    choose = choose_palette_command if chooser is None else chooser
    try:
        _run_palette(env, choose, reporter)
        return 0
    except (PluginError, OSError) as error:
        reporter(f"Paleta de comandos falhou: {error}")
        reader("Pressione Enter para fechar…")
        return 1


def enabled_commands(config: PluginConfig) -> tuple[tuple[str, str], ...]:
    """Return enabled entrypoint/title pairs; example: ``enabled_commands(config)``."""
    commands: list[tuple[str, str]] = []
    if config.restart_fresh_action_enabled:
        commands.append(("restart-fresh-confirm", "Restart AI Agent Fresh"))
    if config.switch_agent_action_enabled:
        commands.append(("switch-agent-confirm", "Trocar agente"))
    return tuple(commands)


def choose_palette_command(commands: tuple[tuple[str, str], ...],
                           executor: FzfExecutor = subprocess.run) -> str | None:
    """Pick one enabled command with fzf; example: ``choose_palette_command(commands)``."""
    lines = [f"{entrypoint}\t{title}" for entrypoint, title in commands]
    output = _invoke_fzf(executor, palette_fzf_arguments(), lines)
    if not output:
        return None
    selected = output[0].split("\t", 1)[0]
    if selected not in {entrypoint for entrypoint, _ in commands}:
        raise PluginError(f"selected command {selected!r}: expected one of {[item[0] for item in commands]!r}")
    return selected


def palette_fzf_arguments() -> list[str]:
    """Return palette keyboard contract; example: ``palette_fzf_arguments()``."""
    return [
        "fzf", "--ansi", "--disabled", "--delimiter=\t", "--with-nth=2..",
        "--prompt=Comandos> ", "--header=Comandos do AI Memory · Enter executa · q cancela",
        "--bind=j:down,k:up,q:abort", "--bind=start:pos(1)",
    ]


def _run_palette(environment: dict[str, str], chooser, reporter) -> None:
    pane_id, tab_id, workspace_id, checkout = require_runtime_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    commands = enabled_commands(config)
    if not commands:
        reporter("Nenhum comando de pane habilitado.")
        return
    target = chooser(commands)
    if target is None:
        return
    open_source_popup(environment, target, workspace_id, tab_id, pane_id, checkout)


def _invoke_fzf(executor: FzfExecutor, arguments: list[str], lines: list[str]) -> list[str]:
    result = executor(
        arguments, input="\n".join(lines) + "\n", check=False, capture_output=True, text=True,
    )
    if result.returncode not in {0, 1, 130}:
        raise PluginError(f"fzf exit {result.returncode}: expected selection or cancel")
    return result.stdout.rstrip("\n").splitlines()
