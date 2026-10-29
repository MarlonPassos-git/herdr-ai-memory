"""Resolve AI Memory scope and checkout identity without mutations."""

from pathlib import Path
import json
import subprocess

from .errors import PluginError
from .models import ProjectScope


def project_contains_workstream(project: str, workspace: str, workstream_id: str,
                               checkout: Path, runner=subprocess.run) -> bool:
    """Certify a CLI project alias by exact workstream ID using read-only listing.

    Usage example: ``project_contains_workstream("app", "default", run.workstream_id, root)``.
    """
    arguments = ["ai-memory", "workstreams", "--workspace", workspace, "--project", project,
                 "--limit", "100", "--json"]
    try:
        result = runner(arguments, cwd=checkout, check=False, capture_output=True,
                        text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PluginError("project scope: expected readable AI Memory workstream listing") from error
    if result.returncode != 0:
        raise PluginError("project scope: expected successful AI Memory workstream listing")
    try:
        rows = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise PluginError("project scope: expected JSON workstream listing") from error
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PluginError("project scope: expected JSON array of workstream objects")
    return any(row.get("workstream_id") == workstream_id for row in rows)


def resolve_scope(cwd: Path, home: Path | None = None) -> ProjectScope:
    """Apply AI Memory marker rules and Git-root fallback.

    Usage example: ``resolve_scope(Path.cwd())``.
    """
    canonical_cwd = cwd.resolve(strict=True)
    checkout_root = resolve_checkout_root(canonical_cwd)
    main_repo_root = resolve_main_repo_root(canonical_cwd, checkout_root)
    marker_path = find_nearest_marker(canonical_cwd, home or Path.home(), checkout_root)
    marker_values = read_marker_values(marker_path) if marker_path else {}
    workspace = marker_values.get("workspace", "default")
    project = resolve_project(marker_values, canonical_cwd, main_repo_root)
    return ProjectScope(workspace, project, checkout_root)


def resolve_checkout_root(cwd: Path) -> Path:
    """Return Git worktree root or canonical non-Git directory.

    Usage example: ``resolve_checkout_root(Path.cwd())``.
    """
    result = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
        check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return cwd.resolve(strict=True)
    return Path(result.stdout.strip()).resolve(strict=True)


def resolve_main_repo_root(cwd: Path, checkout_root: Path) -> Path:
    """Return main repository root shared by linked worktrees.

    Usage example: ``resolve_main_repo_root(Path.cwd(), Path.cwd())``.
    """
    result = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return checkout_root
    common_directory = Path(result.stdout.strip()).resolve(strict=True)
    return common_directory.parent if common_directory.name == ".git" else checkout_root


def find_nearest_marker(cwd: Path, home: Path, checkout_root: Path) -> Path | None:
    """Find nearest marker within AI Memory walk boundary.

    Usage example: ``find_nearest_marker(Path.cwd(), Path.home(), Path.cwd())``.
    """
    boundary = home.resolve() if cwd.is_relative_to(home.resolve()) else checkout_root
    current = cwd
    while True:
        marker = current / ".ai-memory.toml"
        if marker.is_file():
            return marker
        if current == boundary or current.parent == current:
            return None
        current = current.parent


def read_marker_values(marker_path: Path) -> dict[str, str]:
    """Read supported root marker keys with upstream-compatible parsing.

    Usage example: ``read_marker_values(Path(".ai-memory.toml"))``.
    """
    values: dict[str, str] = {}
    for line in marker_path.read_text(encoding="utf-8").splitlines():
        for key in ("workspace", "project", "project_strategy"):
            parsed = parse_marker_line(line, key)
            if parsed is not None and key not in values:
                values[key] = parsed
    return values


def parse_marker_line(line: str, key: str) -> str | None:
    """Parse first quoted root-style assignment used by AI Memory.

    Usage example: ``parse_marker_line('project = \"app\"', 'project')``.
    """
    stripped = line.lstrip()
    if not stripped.startswith(key):
        return None
    remainder = stripped[len(key):].lstrip()
    if not remainder.startswith("="):
        return None
    quoted = remainder[1:].lstrip()
    if not quoted.startswith('"') or '"' not in quoted[1:]:
        return None
    return quoted[1:quoted.find('"', 1)]


def resolve_project(values: dict[str, str], cwd: Path, checkout_root: Path) -> str:
    """Resolve pinned, marker-derived, or Git-root project name.

    Usage example: ``resolve_project({}, Path.cwd(), Path.cwd())``.
    """
    if "project" in values:
        return values["project"]
    strategy = values.get("project_strategy")
    if values and strategy not in {"repo-root", "repo_root"}:
        return cwd.name
    return checkout_root.name
