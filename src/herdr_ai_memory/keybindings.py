"""Manage the single Herdr keybinding owned by the Restart Fresh feature."""

from pathlib import Path
import os
import tomllib

from .errors import PluginError

START_MARKER = "# BEGIN herdr-ai-memory: restart-fresh-action"
END_MARKER = "# END herdr-ai-memory: restart-fresh-action"
RESTART_FRESH_BINDING = """# BEGIN herdr-ai-memory: restart-fresh-action
[[keys.command]]
key = "prefix+f"
type = "plugin_action"
command = "marlonpassos.herdr-ai-memory.restart-codex-fresh"
description = "Restart AI Agent Fresh"
# END herdr-ai-memory: restart-fresh-action
"""


def herdr_config_path(environment: dict[str, str] | None = None) -> Path:
    """Resolve Herdr config path; example: ``herdr_config_path(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    config_root = Path(env.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return config_root / "herdr/config.toml"


def sync_restart_fresh_binding(config_path: Path, enabled: bool) -> bool:
    """Reconcile managed binding; example: ``sync_restart_fresh_binding(path, True)``."""
    original = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    unmanaged = _without_managed_binding(original)
    if enabled:
        _require_available_shortcut(unmanaged)
    updated = _append_binding(unmanaged) if enabled else unmanaged
    if updated == original:
        return False
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(updated, encoding="utf-8")
    return True


def _without_managed_binding(content: str) -> str:
    start = content.find(START_MARKER)
    end = content.find(END_MARKER)
    if start < 0 and end < 0:
        return content
    if start < 0 or end < start:
        raise PluginError(f"managed keybinding markers {(start, end)!r}: expected matching ordered pair")
    suffix = end + len(END_MARKER)
    if suffix < len(content) and content[suffix] == "\n":
        suffix += 1
    return content[:start].rstrip() + ("\n" if content[:start].strip() else "") + content[suffix:].lstrip("\n")


def _require_available_shortcut(content: str) -> None:
    if not content.strip():
        return
    try:
        values = tomllib.loads(content)
    except tomllib.TOMLDecodeError as error:
        raise PluginError(f"Herdr config content: expected valid TOML: {error}") from error
    commands = values.get("keys", {}).get("command", [])
    if any(_uses_restart_shortcut(item.get("key")) for item in commands if isinstance(item, dict)):
        raise PluginError("manual keybinding 'prefix+f': expected shortcut available for Restart AI Agent Fresh")


def _uses_restart_shortcut(value: object) -> bool:
    if isinstance(value, str):
        return value == "prefix+f"
    if not isinstance(value, list):
        return False
    return "prefix+f" in value


def _append_binding(content: str) -> str:
    prefix = content.rstrip()
    if not prefix:
        return RESTART_FRESH_BINDING
    separator = "\n\n"
    return f"{prefix}{separator}{RESTART_FRESH_BINDING}"
