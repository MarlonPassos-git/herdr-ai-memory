"""Discover and validate local Git checkouts."""

from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess

from .errors import PluginError

GitExecutor = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class GitCheckout:
    root: Path
    common_dir: Path
    repository_id: str
    linked: bool = False


@dataclass(frozen=True)
class GitWorktree:
    checkout: GitCheckout
    branch: str | None
    commit: str
    repository_root: Path


def _git_output(cwd: Path, *arguments: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(cwd), *arguments], check=False, capture_output=True,
    )
    return os.fsdecode(result.stdout) if result.returncode == 0 else None


def git_checkout(cwd: Path) -> GitCheckout | None:
    """Read the effective checkout and shared repository identity from Git."""
    root = _git_output(cwd, "rev-parse", "--show-toplevel")
    common = _git_output(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    git_dir = _git_output(cwd, "rev-parse", "--absolute-git-dir")
    if root is None or common is None or git_dir is None:
        return None
    try:
        checkout_root = Path(root.removesuffix("\n")).resolve(strict=True)
        common_dir = Path(common.removesuffix("\n")).resolve(strict=True)
        checkout_git_dir = Path(git_dir.removesuffix("\n")).resolve(strict=True)
        info = common_dir.stat()
    except (OSError, RuntimeError):
        return None
    # The directory may be replaced at the same path by another repository.
    repository_id = f"{common_dir} (device {info.st_dev}, inode {info.st_ino})"
    return GitCheckout(checkout_root, common_dir, repository_id, linked=checkout_git_dir != common_dir)


def require_checkout(expected_root: Path, repository_id: str | None = None,
                     *, observed: Path | None = None) -> GitCheckout | None:
    """Validate a checkout before opening or launching, including repository replacement."""
    path = expected_root if observed is None else observed
    try:
        canonical = path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise PluginError(f"checkout {path}: unavailable; expected checkout {expected_root}") from error
    if canonical != expected_root:
        raise PluginError(f"checkout {path}: found path {canonical}; expected checkout {expected_root}")
    checkout = git_checkout(canonical)
    if checkout is not None and checkout.root != expected_root:
        raise PluginError(f"checkout {path}: found Git root {checkout.root}; expected checkout {expected_root}")
    found_id = checkout.repository_id if checkout else None
    if repository_id is not None and found_id != repository_id:
        raise PluginError(f"checkout {expected_root}: found repository {found_id!r}; "
                          f"expected repository {repository_id!r}")
    return checkout


def _worktree_entries(cwd: Path) -> list[str]:
    output = _git_output(cwd, "worktree", "list", "--porcelain", "-z")
    return output.split("\0\0") if output else []


def _primary_path(entries: list[str]) -> Path:
    field = entries[0].split("\0", 1)[0]
    return Path(field.removeprefix("worktree ")).resolve()


def worktree_repository_root(cwd: Path) -> Path | None:
    """Return the primary Git checkout or the bare repository hosting the worktrees."""
    entries = _worktree_entries(cwd)
    return _primary_path(entries) if entries else None


def discover_worktrees(cwd: Path) -> tuple[GitWorktree, ...]:
    """List usable Git worktrees in the same repository as the source checkout."""
    source = git_checkout(cwd)
    if source is None:
        return ()
    entries = _worktree_entries(cwd)
    if not entries:
        return ()
    repository_root = _primary_path(entries)
    worktrees = []
    for entry in entries:
        fields = dict((key, value) for key, _, value in
                      (field.partition(" ") for field in entry.split("\0")))
        if "worktree" not in fields or "bare" in fields or "prunable" in fields:
            continue
        try:
            root = Path(fields["worktree"]).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        checkout = source if source.root == root else git_checkout(root)
        if checkout is None or checkout.root != root or checkout.repository_id != source.repository_id:
            continue
        branch = fields.get("branch")
        worktrees.append(GitWorktree(checkout, branch.removeprefix("refs/heads/") if branch else None,
                                      fields.get("HEAD", ""), repository_root))
    return tuple(worktrees)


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
