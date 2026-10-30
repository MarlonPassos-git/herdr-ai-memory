"""Call official AI Memory managed-run HTTP endpoints."""

import json
import os
from pathlib import Path
import subprocess
import tomllib
import uuid
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .agents import agent_kind
from .errors import PluginError
from .models import ActiveRunIdentity, ProjectScope


class AiMemoryRunClient:
    """Verify and cancel runs through AI Memory's official server API.

    Usage example: ``AiMemoryRunClient().cancel(identity)``.
    """

    def __init__(self, environment: dict[str, str] | None = None, opener=urlopen,
                 database_path: Path | None = None, runner=subprocess.run,
                 executable: str = "ai-memory"):
        self.environment = dict(os.environ) if environment is None else dict(environment)
        if database_path is not None:
            self.environment = _merge_ai_memory_config(self.environment, database_path)
        self.opener = opener
        self.runner = runner
        self.executable = executable
        self.data_dir = database_path.parent.parent if database_path is not None else None

    @property
    def endpoint(self) -> str:
        """Return the configured server, including any reverse-proxy mount."""
        return self.environment.get("AI_MEMORY_SERVER_URL", "http://127.0.0.1:49374").rstrip("/")

    def project_candidates(self, scope: ProjectScope) -> tuple[list[ProjectScope], bool]:
        """List only matching projects the authenticated operator may write."""
        result = self._request("POST", self.endpoint + "/workstream/project-candidates",
                               self.environment.get("AI_MEMORY_AUTH_TOKEN"),
                               {"workspace": scope.workspace, "project": scope.project})
        candidates = result.get("candidates")
        if not isinstance(candidates, list) or not isinstance(result.get("truncated"), bool):
            raise PluginError("project candidates: expected candidates array and truncated boolean from AI Memory 3.3+")
        choices = []
        for row in candidates:
            if not isinstance(row, dict) or row.get("workspace") != scope.workspace:
                raise PluginError("project candidates: expected projects in the requested workspace")
            name = row.get("project")
            if not isinstance(name, str) or not name or any(ord(c) < 32 for c in name):
                raise PluginError(f"project name {name!r}: expected non-empty text without control characters")
            try:
                identifier = str(uuid.UUID(row.get("project_id", "")))
            except (ValueError, TypeError, AttributeError) as error:
                raise PluginError(f"project id {row.get('project_id')!r}: expected UUID") from error
            choices.append(ProjectScope(scope.workspace, name, scope.checkout_root, identifier))
        if len({row.project_id for row in choices}) != len(choices):
            raise PluginError("project candidates: expected unique project IDs")
        return choices, result["truncated"]

    def list_workstreams(self, scope: ProjectScope) -> list[dict]:
        """Authorize project-ID discovery with the official checkout fingerprinting CLI."""
        arguments = [self.executable, "workstreams", "--workspace", scope.workspace]
        if self.data_dir is not None:
            arguments.extend(["--data-dir", str(self.data_dir)])
        if scope.project_id:
            arguments.append(f"--project-id={scope.project_id}")
        else:
            arguments.extend(["--project", scope.project])
        arguments.extend(["--limit", "100", "--json"])
        try:
            result = self.runner(arguments, cwd=scope.checkout_root, env=self.environment,
                                 check=False, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as error:
            raise PluginError("project selection: expected readable official workstream listing") from error
        if result.returncode:
            raise PluginError(f"project selection: AI Memory refused the scope: {result.stderr.strip()}")
        try:
            rows = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise PluginError("workstreams: expected JSON array from AI Memory") from error
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise PluginError("workstreams: expected JSON array of objects from AI Memory")
        return rows

    def cancel(self, identity: ActiveRunIdentity, endpoint: str | None = None, token: str | None = None) -> None:
        """Verify run identity, then invoke its idempotent cancel endpoint.

        Usage example: ``client.cancel(active_run)``.
        """
        base = (endpoint or self.environment.get("AI_MEMORY_SERVER_URL") or "http://127.0.0.1:49374").rstrip("/")
        bearer = token or self.environment.get("AI_MEMORY_AUTH_TOKEN")
        status = self._request("GET", f"{base}/workstream/runs/{identity.run_id}", bearer)
        if not _verify_remote_identity(status, identity):
            return
        self._request("POST", f"{base}/workstream/runs/{identity.run_id}/cancel", bearer)

    def finalize_session(self, identity: ActiveRunIdentity, workspace: str | None,
                         project: str | None) -> bool:
        """Finalize exact orphan session; example: ``client.finalize_session(run, "w", "p")``."""
        if identity.native_session_id is None:
            return False
        if identity.scope_by_id:
            return self._finalize_pinned_session(identity, workspace, project)
        if not workspace or not project:
            found = (workspace, project)
            raise PluginError(f"AI Memory session scope {found!r}: expected workspace and project")
        arguments = [
            self.executable, "finalize-session", "--agent", agent_kind(identity.agent),
            "--workspace", workspace, "--project", project,
            "--session-id", identity.native_session_id, "--json",
        ]
        result = self.runner(arguments, cwd=identity.cwd, check=False,
                             capture_output=True, text=True)
        if result.returncode != 0:
            raise PluginError(
                f"AI Memory session {identity.native_session_id!r}: "
                f"expected successful finalize-session: {result.stderr.strip()}",
            )
        return True

    def _finalize_pinned_session(self, identity: ActiveRunIdentity, workspace: str | None,
                                  project: str | None) -> bool:
        # The official hook validates the active ID-pinned run, operator, project
        # write access, harness, checkout and exact linked native session. Using
        # the synchronous batch route also distinguishes a committed end from a drop.
        if not workspace or not project or not identity.project_id:
            raise PluginError("pinned session: expected workspace, project and project ID")
        bearer = self.environment.get("AI_MEMORY_AUTH_TOKEN")
        status = self._request("GET", self.endpoint + f"/workstream/runs/{identity.run_id}", bearer)
        active = _verify_remote_identity(status, identity)
        exact_native = (status.get("native_session_id") == identity.native_session_id
                        and status.get("native_session_linked") is True)
        if not active or not exact_native:
            raise PluginError("pinned session: expected active run with the exact linked native session")
        scope = ProjectScope(workspace, project, identity.cwd, identity.project_id)
        rows = self.list_workstreams(scope)
        if not any(row.get("workstream_id") == identity.workstream_id for row in rows):
            raise PluginError("pinned session: expected exact workstream in the authorized project and checkout")
        query = urlencode({"event": "session-end", "agent": agent_kind(identity.agent),
                           "cwd": str(identity.cwd), "managed_run": identity.run_id})
        result = self._request("POST", self.endpoint + "/hook/batch", bearer, [{
            "url": self.endpoint + "/hook?" + query,
            "body": {"session_id": identity.native_session_id, "cwd": str(identity.cwd)},
        }], timeout=30)
        outcomes = result.get("results")
        committed = (isinstance(outcomes, list) and len(outcomes) == 1 and outcomes[0] in (
            {"index": 0, "outcome": "stored"}, {"index": 0, "outcome": "replayed"},
            {"index": 0, "outcome": "resumed"}, {"index": 0, "outcome": "ignored_end"},
        ))
        if result.get("accepted") != 1 or not committed:
            raise PluginError("pinned session: expected a committed exact-session end; wrapper kept running")
        return True

    def _request(self, method: str, url: str, token: str | None, body=None,
                  *, timeout: int = 2) -> dict:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, method=method, headers=headers,
                          data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener(request, timeout=timeout) as response:
                payload = response.read()
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise PluginError(f"AI Memory endpoint {url!r}: expected successful {method}: {error}") from error
        try:
            result = json.loads(payload) if payload else {}
        except (ValueError, UnicodeError) as error:
            raise PluginError(f"AI Memory endpoint {url!r}: expected JSON object") from error
        if not isinstance(result, dict):
            raise PluginError(f"AI Memory endpoint {url!r}: expected JSON object")
        return result


def _verify_remote_identity(status: dict, identity: ActiveRunIdentity) -> bool:
    expected = (identity.run_id, identity.workstream_id, agent_kind(identity.agent))
    actual = (status.get("run_id"), status.get("workstream_id"), status.get("agent"))
    if actual != expected:
        raise PluginError(f"AI Memory run identity {actual!r}: expected {expected!r}")
    state = status.get("state")
    if state not in {"active", "finished", "expired"}:
        raise PluginError(f"AI Memory run state {state!r}: expected active, finished, or expired")
    return state == "active"


def _merge_ai_memory_config(environment: dict[str, str], database_path: Path) -> dict[str, str]:
    merged = dict(environment)
    data_dir = database_path.parent.parent
    config_path = data_dir / "config.toml"
    if not config_path.is_file():
        _set_config_value(merged, "AI_MEMORY_AUTH_TOKEN", _read_stored_hook_token(data_dir))
        return merged
    try:
        values = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PluginError(f"AI Memory config {config_path}: expected readable TOML: {error}") from error
    _set_config_value(merged, "AI_MEMORY_SERVER_URL", values.get("server_url"))
    auth = values.get("auth", {})
    if isinstance(auth, dict):
        _set_config_value(merged, "AI_MEMORY_AUTH_TOKEN", auth.get("bearer_token"))
    _set_config_value(merged, "AI_MEMORY_AUTH_TOKEN", _read_stored_hook_token(data_dir))
    return merged


def _read_stored_hook_token(data_dir: Path) -> str | None:
    """Read AI Memory v2's private hook credential; example: ``read(data_dir)``."""
    token_path = data_dir / "auth-token"
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise PluginError(f"AI Memory auth token {token_path}: expected readable text: {error}") from error
    return token or None


def _set_config_value(environment: dict[str, str], key: str, value: object) -> None:
    if key in environment or value is None:
        return
    if not isinstance(value, str) or not value:
        raise PluginError(f"AI Memory config value {value!r}: expected non-empty {key} string")
    environment[key] = value
