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
    config_path.write_text(f'database_path = "{DEFAULT_DATABASE_PATH}"\n', encoding="utf-8")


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
    return PluginConfig(Path(database_path).expanduser())
