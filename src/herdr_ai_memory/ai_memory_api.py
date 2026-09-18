"""Call official AI Memory managed-run HTTP endpoints."""

import json
import os
from pathlib import Path
import subprocess
import tomllib
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .agents import agent_kind
from .errors import PluginError
from .models import ActiveRunIdentity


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

    def _request(self, method: str, url: str, token: str | None) -> dict:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        request = Request(url, method=method, headers=headers)
        try:
            with self.opener(request, timeout=2) as response:
                payload = response.read()
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise PluginError(f"AI Memory endpoint {url!r}: expected successful {method}: {error}") from error
        return json.loads(payload) if payload else {}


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
