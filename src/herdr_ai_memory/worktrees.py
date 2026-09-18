"""Validate user-selected Git worktree branch names."""

from collections.abc import Callable
from pathlib import Path
import subprocess

GitExecutor = Callable[..., subprocess.CompletedProcess[str]]


def linked_worktree_roots(cwd: Path, executor: GitExecutor = subprocess.run) -> tuple[Path, ...]:
    """List existing linked checkout roots; example: ``linked_worktree_roots(Path.cwd())``."""
    result = executor(
        ["git", "-C", str(cwd), "worktree", "list", "--porcelain"],
        check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return (cwd.resolve(strict=True),)
    roots = [_canonical_worktree_line(line) for line in result.stdout.splitlines()]
    return tuple(root for root in roots if root is not None)


def _canonical_worktree_line(line: str) -> Path | None:
    if not line.startswith("worktree "):
        return None
    try:
        return Path(line.removeprefix("worktree ")).resolve(strict=True)
    except OSError:
        return None


def validate_worktree_branch(cwd: Path, branch: str,
                             executor: GitExecutor = subprocess.run) -> str | None:
    """Return an actionable Git branch error; example: ``validate_worktree_branch(cwd, "fix")``."""
    result = executor(
        ["git", "-C", str(cwd), "check-ref-format", "--branch", branch],
        check=False, capture_output=True, text=True,
    )
    if result.returncode == 0:
        return None
    return f"invalid branch {branch!r}: expected a name accepted by git check-ref-format --branch"
