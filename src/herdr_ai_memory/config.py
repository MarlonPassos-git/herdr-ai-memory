"""Read and initialize user-editable plugin configuration."""

from pathlib import Path
import subprocess
import tomllib

from .agents import canonical_harness
from .errors import PluginError
from .models import PluginConfig

DEFAULT_DATABASE_PATH = Path.home() / ".local/share/ai-memory/db/memory.sqlite"
PLUGIN_ID = "marlonpassos.herdr-ai-memory"


def plugin_config_dir(herdr: str, runner=subprocess.run) -> Path:
    """Resolve plugin-owned config through Herdr's official API.

    Usage example: ``plugin_config_dir("herdr")``.
    """
    try:
        result = runner(
            [herdr, "plugin", "config-dir", PLUGIN_ID], check=False,
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PluginError(f"Herdr plugin config directory discovery failed: {error}") from error
    if result.returncode != 0:
        raise PluginError(f"herdr config-dir failed: {result.stderr.strip()}")
    raw_path = result.stdout.strip()
    if not raw_path or not Path(raw_path).is_absolute():
        raise PluginError(f"Herdr plugin config directory {raw_path!r}: expected absolute directory path")
    return Path(raw_path).resolve()


def ensure_config(config_path: Path) -> None:
    """Create default config only when no config exists.

    Usage example: ``ensure_config(Path("config.toml"))``.
    """
    if config_path.exists():
        return
    config_path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        f'database_path = "{DEFAULT_DATABASE_PATH}"\n\n'
        "[restart_fresh_action]\n"
        "enabled = true\n\n"
        "[switch_agent_action]\n"
        "enabled = true\n\n"
        "[agent_selector]\n"
        'default = "codex"\n'
        "auto_detect = true\n"
    )
    config_path.write_text(content, encoding="utf-8")


def ensure_restart_fresh_option(config_path: Path) -> None:
    """Append missing feature option; example: ``ensure_restart_fresh_option(path)``."""
    content = config_path.read_text(encoding="utf-8")
    try:
        values = tomllib.loads(content)
    except tomllib.TOMLDecodeError as error:
        raise PluginError(f"invalid config {config_path}: expected TOML: {error}") from error
    if "restart_fresh_action" in values:
        return
    suffix = "\n\n[restart_fresh_action]\nenabled = true\n"
    config_path.write_text(content.rstrip() + suffix, encoding="utf-8")


def ensure_switch_agent_option(config_path: Path) -> None:
    """Append missing switch option; example: ``ensure_switch_agent_option(path)``."""
    content = config_path.read_text(encoding="utf-8")
    try:
        values = tomllib.loads(content)
    except tomllib.TOMLDecodeError as error:
        raise PluginError(f"invalid config {config_path}: expected TOML: {error}") from error
    if "switch_agent_action" in values:
        return
    suffix = "\n\n[switch_agent_action]\nenabled = true\n"
    config_path.write_text(content.rstrip() + suffix, encoding="utf-8")


def load_config(config_path: Path) -> PluginConfig:
    """Load config while rejecting missing or malformed database paths.

    Usage example: ``load_config(Path("config.toml"))``.
    """
    try:
        values = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PluginError(f"invalid config {config_path}: expected TOML: {error}") from error
    database_path = values.get("database_path")
    if not isinstance(database_path, str) or not database_path:
        raise PluginError(f"invalid database_path {database_path!r}: expected non-empty string")
    enabled = _restart_fresh_enabled(values.get("restart_fresh_action", {}))
    switch_enabled = _switch_agent_enabled(values.get("switch_agent_action", {}))
    default, agents, auto_detect = _agent_selector_options(values.get("agent_selector", {}))
    return PluginConfig(Path(database_path).expanduser(), enabled, default, agents, auto_detect,
                        switch_enabled)


def _restart_fresh_enabled(value: object) -> bool:
    if not isinstance(value, dict):
        raise PluginError(f"invalid restart_fresh_action {value!r}: expected TOML table")
    enabled = value.get("enabled", True)
    if not isinstance(enabled, bool):
        raise PluginError(f"invalid restart_fresh_action.enabled {enabled!r}: expected boolean")
    return enabled


def _switch_agent_enabled(value: object) -> bool:
    if not isinstance(value, dict):
        raise PluginError(f"invalid switch_agent_action {value!r}: expected TOML table")
    enabled = value.get("enabled", True)
    if not isinstance(enabled, bool):
        raise PluginError(f"invalid switch_agent_action.enabled {enabled!r}: expected boolean")
    return enabled


def _agent_selector_options(value: object) -> tuple[str, tuple[str, ...], bool]:
    if not isinstance(value, dict):
        raise PluginError(f"invalid agent_selector {value!r}: expected TOML table")
    default = _canonical_config_agent(value.get("default", "codex"), "agent_selector.default")
    agents = _configured_agent_list(value.get("agents", []))
    auto_detect = value.get("auto_detect", True)
    if not isinstance(auto_detect, bool):
        raise PluginError(f"invalid agent_selector.auto_detect {auto_detect!r}: expected boolean")
    if agents and default not in agents:
        raise PluginError(f"invalid agent_selector.default {default!r}: expected member of agents {agents!r}")
    return default, agents, auto_detect


def _configured_agent_list(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(agent, str) for agent in value):
        raise PluginError(f"invalid agent_selector.agents {value!r}: expected array of agent strings")
    canonical = tuple(_canonical_config_agent(agent, "agent_selector.agents") for agent in value)
    if len(canonical) != len(set(canonical)):
        raise PluginError(f"invalid agent_selector.agents {value!r}: expected unique canonical agents")
    return canonical


def _canonical_config_agent(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise PluginError(f"invalid {field} {value!r}: expected non-empty agent string")
    return canonical_harness(value)
