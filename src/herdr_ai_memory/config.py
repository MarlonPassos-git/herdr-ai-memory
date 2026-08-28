"""Read and initialize user-editable plugin configuration."""

from pathlib import Path
import subprocess
import tomllib

from .errors import PluginError
from .models import PluginConfig

DEFAULT_DATABASE_PATH = Path.home() / ".local/share/ai-memory/db/memory.sqlite"
PLUGIN_ID = "marlonpassos.herdr-ai-memory"


def plugin_config_dir(herdr: str, runner=subprocess.run) -> Path:
    """Resolve plugin-owned config through Herdr's official API.

    Usage example: ``plugin_config_dir("herdr")``.
    """
    result = runner(
        [herdr, "plugin", "config-dir", PLUGIN_ID], check=False,
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise PluginError(f"herdr config-dir failed: {result.stderr.strip()}")
    return Path(result.stdout.strip()).resolve()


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
        "enabled = true\n"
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
    return PluginConfig(Path(database_path).expanduser(), enabled)


def _restart_fresh_enabled(value: object) -> bool:
    if not isinstance(value, dict):
        raise PluginError(f"invalid restart_fresh_action {value!r}: expected TOML table")
    enabled = value.get("enabled", True)
    if not isinstance(enabled, bool):
        raise PluginError(f"invalid restart_fresh_action.enabled {enabled!r}: expected boolean")
    return enabled
