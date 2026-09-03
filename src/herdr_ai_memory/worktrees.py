"""Validate user-selected Git worktree branch names."""

from collections.abc import Callable
from pathlib import Path
import subprocess

GitExecutor = Callable[..., subprocess.CompletedProcess[str]]


def validate_worktree_branch(cwd: Path, branch: str,
                             executor: GitExecutor = subprocess.run) -> str | None:
    """Return an actionable Git branch error; example: ``validate_worktree_branch(cwd, "fix")``."""
    result = executor(
        ["git", "-C", str(cwd), "check-ref-format", "--branch", branch],
        check=False, capture_output=True, text=True,
    )
    if result.returncode == 0:
        return None
    return f"branch {branch!r} inválida: esperado nome aceito por git check-ref-format --branch"
