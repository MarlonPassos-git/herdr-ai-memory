"""Explicit project selection and checkout-local UUID bindings."""

import hashlib
import json
import os
import subprocess
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit, urlunsplit

from .ai_memory_api import AiMemoryRunClient
from .database import AmbiguousProjectError
from .errors import PluginError
from .locking import file_lock
from .models import ProjectScope


class ProjectSelectionRequired(PluginError):
    """Defer unattended restore until a human resolves the project collision."""


class ProjectSelectionCancelled(PluginError):
    """Leave the checkout and existing launches intact after selection cancel."""


def resolve_project_scope(scope: ProjectScope, repository, config_dir: Path, *,
                          interactive: bool = True, api=None, chooser=None) -> ProjectScope:
    """Resolve ambiguous names by authorized UUID, remembering an explicit choice.

    Name-only projects retain compatibility with older AI Memory versions. A
    binding grants no access: the official CLI rechecks server permissions and
    checkout fingerprints before each use. Cold restore never chooses a row.
    """
    path = config_dir / "projects.json"
    client = api
    if scope.project_id is None and path.exists():
        client = client or AiMemoryRunClient(database_path=repository.database_path)
        identifier = _read_bindings(path).get(_binding_key(scope, client.endpoint))
        if identifier is not None:
            scope = replace(scope, project_id=_project_id(identifier))
    if scope.project_id is not None:
        repository.list_for(scope)
        client = client or AiMemoryRunClient(database_path=repository.database_path)
        client.list_workstreams(scope)
        return scope
    try:
        repository.list_for(scope)
        return scope
    except AmbiguousProjectError:
        if not interactive:
            raise ProjectSelectionRequired(
                f"project {scope.project!r}: choose its project in herdr-ai-memory before restoring",
            ) from None
    client = client or AiMemoryRunClient(database_path=repository.database_path)
    choices, truncated = client.project_candidates(scope)
    if not choices:
        raise PluginError(f"project {scope.project!r}: expected an authorized writable project")
    selected = (chooser or choose_project)(choices, truncated)
    if selected is None:
        raise ProjectSelectionCancelled("project selection canceled; existing work is preserved")
    if selected not in choices:
        raise PluginError("project selection: expected exactly one authorized listed project")
    # Retain the requested name as a display/compatibility label. Only the UUID
    # selects the server project; never send both name and ID selectors.
    resolved = cast(ProjectScope, replace(scope, project_id=selected.project_id))
    repository.list_for(resolved)
    client.list_workstreams(resolved)
    key = _binding_key(scope, client.endpoint)
    with file_lock(path.with_suffix(".lock")):
        bindings = _read_bindings(path)
        bindings[key] = resolved.project_id
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            try:
                json.dump(bindings, handle)
                handle.flush()
                os.fsync(handle.fileno())
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    return resolved


def choose_project(choices: list[ProjectScope], truncated: bool,
                    runner=subprocess.run) -> ProjectScope | None:
    """Show project names once on a collision; Enter selects and Escape cancels."""
    rows = {f"{row.project}  [{row.project_id}]": row for row in choices}
    header = "Choose the AI Memory project for this checkout. This choice will be remembered."
    if truncated:
        header += " More matches exist; narrow the project name if yours is missing."
    result = runner(["fzf", "--prompt=AI Memory project> ", "--no-multi", "--header=" + header],
                    input="\n".join(rows) + "\n", check=False, capture_output=True, text=True)
    if result.returncode in {1, 130}:
        return None
    selected = rows.get(result.stdout.rstrip("\n"))
    if result.returncode or selected is None:
        raise PluginError("project selection: expected exactly one listed project")
    return selected


def record_scope(record, checkout: Path) -> ProjectScope:
    """Keep a launch's project identity across actions and unattended restore."""
    return ProjectScope(record.ai_memory_workspace, record.ai_memory_project, checkout,
                        record.ai_memory_project_id)


def _project_id(value) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError) as error:
        raise PluginError(f"project id {value!r}: expected UUID") from error


def _read_bindings(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PluginError(f"project bindings {path}: expected readable JSON object") from error
    if not isinstance(result, dict):
        raise PluginError(f"project bindings {path}: expected JSON object")
    return result


def _binding_key(scope: ProjectScope, endpoint: str) -> str:
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("expected absolute HTTP(S) URL")
    except ValueError as error:
        raise PluginError("AI Memory server URL: expected absolute HTTP(S) URL with a valid port") from error
    # Credentials are never persisted. Reverse-proxy mounts distinguish servers.
    host = (parsed.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    server = urlunsplit((parsed.scheme.lower(), f"{host}:{port}", parsed.path.rstrip("/"), "", ""))
    remotes = subprocess.run(["git", "-C", str(scope.checkout_root), "config", "--get-regexp",
                              r"^remote\..*\.url$"], capture_output=True, text=True, check=False)
    repository = subprocess.run(["git", "-C", str(scope.checkout_root), "rev-parse",
                                 "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, check=False)
    value = (server, scope.workspace, scope.project, str(scope.checkout_root.resolve()),
             repository.stdout.strip(), sorted(remotes.stdout.splitlines()))
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()
