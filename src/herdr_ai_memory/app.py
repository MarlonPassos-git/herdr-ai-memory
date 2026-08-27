"""Composition root for external launcher and popup workflow."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .agents import canonical_harness
from .commands import HerdrClient, LayoutBuilder, build_agent_command
from .config import ensure_config, load_config
from .database import WorkstreamRepository
from .errors import PluginError
from .preflight import require_database, require_executables, require_runtime_context
from .scope import resolve_scope
from .selector import WorkstreamSelector

PLUGIN_ID = "marlonpassos.herdr-ai-memory"


def launch_popup(arguments: list[str] | None = None, environment: dict[str, str] | None = None) -> int:
    """Validate pane context and open 80% by 70% picker popup.

    Usage example: ``launch_popup(["--agent", "codex"], dict(os.environ))``.
    """
    try:
        agent = canonical_harness(_argument_parser().parse_args(arguments).agent)
        env = environment or dict(os.environ)
        pane_id, tab_id = _launcher_context(env)
        cwd = Path.cwd().resolve(strict=True)
        herdr = env.get("HERDR_BIN_PATH") or shutil.which("herdr") or "herdr"
        config_dir = _plugin_config_dir(herdr)
        ensure_config(config_dir / "config.toml")
        return _open_popup(herdr, pane_id, tab_id, cwd, agent)
    except PluginError as error:
        print(f"herdr-ai-memory: {error}", file=sys.stderr)
        return 1


def run_picker(environment: dict[str, str] | None = None) -> int:
    """Select workstream and apply hdl layout from popup.

    Usage example: ``run_picker(dict(os.environ))``.
    """
    try:
        return _execute_picker(environment or dict(os.environ))
    except (PluginError, OSError) as error:
        print(f"herdr-ai-memory: {error}", file=sys.stderr)
        return 1


def _execute_picker(environment: dict[str, str]) -> int:
    agent = canonical_harness(environment.get("HERDR_AI_MEMORY_AGENT", "codex"))
    pane_id, tab_id, cwd = require_runtime_context(environment)
    config_path = Path(environment["HERDR_PLUGIN_CONFIG_DIR"]) / "config.toml"
    config = load_config(config_path)
    herdr = environment.get("HERDR_BIN_PATH", "herdr")
    require_executables(agent, herdr)
    require_database(config)
    scope = resolve_scope(cwd)
    repository = WorkstreamRepository(config.database_path)
    selection = WorkstreamSelector().choose(repository.list_for(scope), lambda name: repository.name_exists(scope, name))
    if selection.action == "cancel":
        return 0
    command = build_agent_command(selection.action, selection.workstream_name or "", agent)
    LayoutBuilder(HerdrClient(herdr)).apply(pane_id, tab_id, cwd, command)
    return 0


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="herdr-ai-memory")
    parser.add_argument("--agent", default="codex", metavar="HARNESS")
    return parser


def _launcher_context(environment: dict[str, str]) -> tuple[str, str]:
    if environment.get("HERDR_ENV") != "1":
        raise PluginError(f"HERDR_ENV {environment.get('HERDR_ENV')!r}: expected '1' inside Herdr pane")
    pane_id = environment.get("HERDR_PANE_ID", "")
    tab_id = environment.get("HERDR_TAB_ID", "")
    if not pane_id or not tab_id:
        raise PluginError(f"pane context {(pane_id, tab_id)!r}: expected HERDR_PANE_ID and HERDR_TAB_ID")
    return pane_id, tab_id


def _plugin_config_dir(herdr: str) -> Path:
    result = subprocess.run(
        [herdr, "plugin", "config-dir", PLUGIN_ID], check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise PluginError(f"herdr config-dir failed: {result.stderr.strip()}")
    return Path(result.stdout.strip()).resolve()


def _open_popup(herdr: str, pane_id: str, tab_id: str, cwd: Path, agent: str) -> int:
    env_values = [
        f"HERDR_AI_MEMORY_SOURCE_PANE={pane_id}", f"HERDR_AI_MEMORY_SOURCE_TAB={tab_id}",
        f"HERDR_AI_MEMORY_SOURCE_CWD={cwd}", f"HERDR_AI_MEMORY_AGENT={agent}",
    ]
    command = [herdr, "plugin", "pane", "open", "--plugin", PLUGIN_ID, "--entrypoint", "picker",
               "--target-pane", pane_id, "--cwd", str(cwd)]
    for value in env_values:
        command.extend(["--env", value])
    result = subprocess.run(command, check=False)
    return result.returncode
