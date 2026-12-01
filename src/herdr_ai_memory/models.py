"""Immutable values shared across plugin modules."""

from dataclasses import dataclass
from pathlib import Path
import re
import uuid


CODEX_PROFILE_PREFIX = "herdr-ai-memory-"
CODEX_PROFILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
_DIGEST = re.compile(r"[a-f0-9]{64}")


def is_installed_codex_profile(name: object) -> bool:
    return (isinstance(name, str) and bool(CODEX_PROFILE_NAME.fullmatch(name))
            and not name.startswith(CODEX_PROFILE_PREFIX))


def is_codex_session_id(value: object) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


@dataclass(frozen=True)
class CodexProfiles:
    """Ordered selection and safe reference to the profile passed to Codex."""

    names: tuple[str, ...] = ()
    identifier: str | None = None
    digest: str | None = None
    home: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.names, (list, tuple)) or not all(
            is_installed_codex_profile(name) for name in self.names
        ):
            raise ValueError("Codex profile names: expected installed profile identifiers")
        object.__setattr__(self, "names", tuple(self.names))
        valid_home = (isinstance(self.home, str) and Path(self.home).is_absolute()
                      and "\x00" not in self.home)
        if (not self.names and self.identifier is None and self.digest is None
                and (self.home is None or valid_home)):
            return
        if (not self.names or len(set(self.names)) != len(self.names)
                or not isinstance(self.digest, str) or not _DIGEST.fullmatch(self.digest)
                or not valid_home):
            raise ValueError("Codex profile selection: expected unique names, a digest, and an absolute home")
        managed = self.identifier == CODEX_PROFILE_PREFIX + self.digest
        installed = len(self.names) == 1 and self.identifier == self.names[0]
        if not (managed or installed):
            raise ValueError("Codex profile identifier: expected the selected name or its composition digest")

    @property
    def label(self) -> str | None:
        return " + ".join(self.names) if self.names else None


@dataclass(frozen=True)
class PluginConfig:
    """Hold validated plugin configuration.

    Usage example: ``PluginConfig(Path("memory.sqlite"), True, "codex")``.
    """

    database_path: Path
    restart_fresh_action_enabled: bool = True
    default_agent: str = "codex"
    configured_agents: tuple[str, ...] = ()
    auto_detect_agents: bool = True
    switch_agent_action_enabled: bool = True


@dataclass(frozen=True)
class ProjectScope:
    """Identify AI Memory workspace, project, and checkout.

    Usage example: ``ProjectScope("default", "app", Path.cwd())``.
    """

    workspace: str
    project: str
    checkout_root: Path
    project_id: str | None = None


@dataclass(frozen=True)
class ActiveRunIdentity:
    """Carry the exact managed-run identity needed for safe termination.

    Usage example: ``ActiveRunIdentity("run", "ws", "codex", "host:1", Path.cwd(), "r", "t")``.
    """

    run_id: str
    workstream_id: str
    agent: str
    lease_owner: str
    cwd: Path
    repo_fingerprint: str
    worktree_fingerprint: str
    native_session_id: str | None = None
    project_id: str | None = None
    scope_by_id: bool = False


@dataclass(frozen=True)
class Workstream:
    """Describe one picker row from AI Memory.

    Usage example: ``Workstream("feature", "codex", 1, False)``.
    """

    name: str
    latest_agent: str | None
    last_activity: int
    active: bool
    active_run: ActiveRunIdentity | None = None
    workspace_name: str = "default"
    checkout_root: Path | None = None
    project_name: str | None = None
    project_id: str | None = None
    codex_session_id: str | None = None


@dataclass(frozen=True)
class WorktreeTarget:
    """Describe Herdr topology created for one Git worktree.

    Usage example: ``WorktreeTarget("w2", "w2:t1", "w2:p1", Path("/repo-fix"))``.
    """

    workspace_id: str
    tab_id: str
    root_pane_id: str
    checkout_root: Path


@dataclass(frozen=True)
class Selection:
    """Describe picker result without leaking fzf formatting.

    Usage example: ``Selection("resume", "feature")``.
    """

    action: str
    workstream_name: str | None = None
    fresh: bool = False
    agent: str | None = None
    worktree_branch: str | None = None
    checkout_root: Path | None = None
    codex_profiles: CodexProfiles | None = None
