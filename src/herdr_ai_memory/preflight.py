"""Fail-fast validation before any Herdr layout mutation."""

import shutil
from collections.abc import Callable
from pathlib import Path

from .agents import HARNESS_EXECUTABLES
from .errors import PluginError
from .models import PluginConfig


def require_executables(
    agent: str, herdr: str = "herdr", finder: Callable[[str], str | None] = shutil.which,
) -> None:
    """Require plugin tools and chosen harness executable.

    Usage example: ``require_executables("codex")``.
    """
    required = [herdr, "fzf", "nvim", "ai-memory", HARNESS_EXECUTABLES[agent]]
    missing = sorted({name for name in required if finder(name) is None})
    if missing:
        raise PluginError(f"missing executables {missing!r}: expected every command on PATH",
                          code="missing_executables")


def require_runtime_context(environment: dict[str, str]) -> tuple[str, str, str, Path]:
    """Validate source pane, tab, and CWD passed into popup.

    Usage example: ``require_runtime_context(dict(os.environ))``.
    """
    pane_id = environment.get("HERDR_AI_MEMORY_SOURCE_PANE", "")
    tab_id = environment.get("HERDR_AI_MEMORY_SOURCE_TAB", "")
    workspace_id = environment.get("HERDR_AI_MEMORY_SOURCE_WORKSPACE", "")
    raw_cwd = environment.get("HERDR_AI_MEMORY_SOURCE_CWD", "")
    if not pane_id or not tab_id or not workspace_id or not raw_cwd:
        found = (pane_id, tab_id, workspace_id, raw_cwd)
        raise PluginError(f"invalid popup context {found!r}: expected pane, tab, workspace, and cwd",
                          code="invalid_popup_context")
    return pane_id, tab_id, workspace_id, Path(raw_cwd).resolve(strict=True)


def require_database(config: PluginConfig) -> None:
    """Require configured SQLite file before changing layout.

    Usage example: ``require_database(PluginConfig(Path("memory.sqlite")))``.
    """
    if not config.database_path.is_file():
        raise PluginError(f"database {config.database_path}: expected existing SQLite file",
                          code="missing_database")
