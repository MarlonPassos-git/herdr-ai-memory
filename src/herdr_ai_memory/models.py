"""Immutable values shared across plugin modules."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PluginConfig:
    """Hold validated plugin configuration.

    Usage example: ``PluginConfig(Path("memory.sqlite"))``.
    """

    database_path: Path


@dataclass(frozen=True)
class ProjectScope:
    """Identify AI Memory workspace, project, and checkout.

    Usage example: ``ProjectScope("default", "app", Path.cwd())``.
    """

    workspace: str
    project: str
    checkout_root: Path


@dataclass(frozen=True)
class Workstream:
    """Describe one picker row from AI Memory.

    Usage example: ``Workstream("feature", "codex", 1, False)``.
    """

    name: str
    latest_agent: str | None
    last_activity: int
    active: bool


@dataclass(frozen=True)
class Selection:
    """Describe picker result without leaking fzf formatting.

    Usage example: ``Selection("resume", "feature")``.
    """

    action: str
    workstream_name: str | None = None

