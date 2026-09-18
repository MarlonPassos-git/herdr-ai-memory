"""Manage the Herdr keybindings owned by this plugin's pane actions."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import os
import tomllib

from .errors import PluginError

PLUGIN_ID = "marlonpassos.herdr-ai-memory"
START_PREFIX = "# BEGIN herdr-ai-memory: "
END_PREFIX = "# END herdr-ai-memory: "


@dataclass(frozen=True)
class ManagedBinding:
    """Describe one marked keybinding installed by the local installer.

    Usage example: ``ManagedBinding("restart-fresh-action", "prefix+f", "restart-codex-fresh", "Restart")``.
    """

    id: str
    key: str
    action: str
    description: str


MANAGED_BINDINGS = (
    ManagedBinding("restart-fresh-action", "prefix+f", "restart-codex-fresh",
                   "Restart AI Agent Fresh"),
    ManagedBinding("switch-agent-action", "prefix+a", "switch-agent", "Trocar agente"),
    ManagedBinding("command-palette-action", "prefix+m", "command-palette",
                   "Comandos do AI Memory"),
)
BINDING_BY_ID = {binding.id: binding for binding in MANAGED_BINDINGS}


def herdr_config_path(environment: dict[str, str] | None = None) -> Path:
    """Resolve Herdr config path; example: ``herdr_config_path(os.environ)``."""
    env = dict(os.environ) if environment is None else dict(environment)
    config_root = Path(env.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return config_root / "herdr/config.toml"


def sync_managed_bindings(config_path: Path, enabled: Mapping[str, bool]) -> bool:
    """Reconcile every managed binding; example: ``sync_managed_bindings(path, {"switch-agent-action": True})``."""
    unknown = sorted(set(enabled) - set(BINDING_BY_ID))
    if unknown:
        raise PluginError(f"managed bindings {unknown!r}: expected known binding ids")
    original = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    unmanaged = _without_managed_bindings(original)
    active = [binding for binding in MANAGED_BINDINGS if enabled.get(binding.id, False)]
    _require_available_shortcuts(unmanaged, active)
    updated = _append_bindings(unmanaged, active)
    if updated == original:
        return False
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(updated, encoding="utf-8")
    return True


def _without_managed_bindings(content: str) -> str:
    pieces: list[str] = []
    cursor = 0
    while True:
        start = content.find(START_PREFIX, cursor)
        if start < 0:
            pieces.append(content[cursor:])
            break
        end = content.find(END_PREFIX, start)
        if end < 0:
            raise PluginError(f"managed keybinding markers {start!r}: expected matching end marker")
        line_end = content.find("\n", end)
        pieces.append(content[cursor:start])
        cursor = len(content) if line_end < 0 else line_end + 1
    return _normalize_removed("".join(pieces))


def _normalize_removed(content: str) -> str:
    stripped = content.strip("\n")
    if not stripped:
        return ""
    return f"{stripped.rstrip()}\n"


def _require_available_shortcuts(content: str, active: list[ManagedBinding]) -> None:
    if not content.strip() or not active:
        return
    try:
        values = tomllib.loads(content)
    except tomllib.TOMLDecodeError as error:
        raise PluginError(f"Herdr config content: expected valid TOML: {error}") from error
    commands = values.get("keys", {}).get("command", [])
    manual = {item.get("key") for item in commands if isinstance(item, dict)}
    for binding in active:
        if _shortcut_in_use(binding.key, manual):
            raise PluginError(
                f"manual keybinding {binding.key!r}: expected shortcut available for "
                f"{binding.description}",
            )


def _shortcut_in_use(key: str, manual: set) -> bool:
    return any(value == key or (isinstance(value, list) and key in value) for value in manual)


def _append_bindings(content: str, active: list[ManagedBinding]) -> str:
    if not active:
        return _normalize_removed(content)
    blocks = "\n".join(_binding_block(binding).rstrip("\n") for binding in active)
    prefix = content.rstrip()
    if not prefix:
        return f"{blocks}\n"
    return f"{prefix}\n\n{blocks}\n"


def _binding_block(binding: ManagedBinding) -> str:
    return (
        f"{START_PREFIX}{binding.id}\n"
        "[[keys.command]]\n"
        f'key = "{binding.key}"\n'
        'type = "plugin_action"\n'
        f'command = "{PLUGIN_ID}.{binding.action}"\n'
        f'description = "{binding.description}"\n'
        f"{END_PREFIX}{binding.id}\n"
    )
