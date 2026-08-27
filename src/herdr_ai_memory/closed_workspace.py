"""Release plugin-owned runs after Herdr's official workspace.closed event."""

import json
import os
from pathlib import Path
import socket
import sys
import time

from .ai_memory_api import AiMemoryRunClient
from .config import load_config
from .database import WorkstreamRepository
from .errors import PluginError
from .processes import ProcfsInspector
from .registry import LaunchRecord, LaunchRegistry
from .scope import resolve_scope


def handle_workspace_closed(environment: dict[str, str] | None = None) -> int:
    """Release leases only for an official explicit workspace-close event.

    Usage example: ``handle_workspace_closed(dict(os.environ))``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        workspace_id = _closed_workspace_id(env)
        config_dir = Path(env["HERDR_PLUGIN_CONFIG_DIR"])
        config = load_config(config_dir / "config.toml")
        registry = LaunchRegistry(config_dir / "launches.json")
        return _release_workspace_records(workspace_id, config.database_path, registry, env)
    except (KeyError, OSError, PluginError) as error:
        print(f"herdr-ai-memory close hook: {error}", file=sys.stderr)
        return 1


def _closed_workspace_id(environment: dict[str, str]) -> str:
    event_name = environment.get("HERDR_PLUGIN_EVENT")
    if event_name != "workspace.closed":
        raise PluginError(f"Herdr event {event_name!r}: expected 'workspace.closed'")
    raw = environment.get("HERDR_PLUGIN_EVENT_JSON", "")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise PluginError(f"Herdr event JSON {raw!r}: expected workspace_closed object") from error
    if payload.get("type") != "workspace_closed" or not isinstance(payload.get("workspace_id"), str):
        raise PluginError(f"Herdr event payload {payload!r}: expected workspace_closed with workspace_id")
    return payload["workspace_id"]


def _release_workspace_records(workspace_id: str, database_path: Path, registry: LaunchRegistry,
                               environment: dict[str, str]) -> int:
    failures = 0
    for record in registry.for_workspace(workspace_id):
        try:
            _release_record(record, database_path, registry, environment)
        except PluginError as error:
            failures += 1
            print(f"herdr-ai-memory close hook: {error}", file=sys.stderr)
    return 1 if failures else 0


def _release_record(record: LaunchRecord, database_path: Path, registry: LaunchRegistry,
                    environment: dict[str, str]) -> None:
    checkout = Path(record.checkout_root).resolve(strict=True)
    scope = resolve_scope(checkout)
    rows = WorkstreamRepository(database_path).list_for(scope)
    workstream = next((item for item in rows if item.name == record.workstream_name), None)
    if workstream is None or workstream.active_run is None:
        registry.remove(checkout, record.workstream_name)
        return
    _wait_for_herdr_teardown(workstream.active_run.lease_owner, ProcfsInspector())
    AiMemoryRunClient(environment, database_path=database_path).cancel(workstream.active_run)
    registry.remove(checkout, record.workstream_name)


def _wait_for_herdr_teardown(lease_owner: str, procfs: ProcfsInspector) -> None:
    host, separator, raw_pid = lease_owner.rpartition(":")
    if not separator or host not in {socket.gethostname(), socket.gethostname().split(".")[0]}:
        raise PluginError(f"lease owner {lease_owner!r}: expected local hostname:PID")
    try:
        pid = int(raw_pid)
    except ValueError as error:
        raise PluginError(f"lease owner {lease_owner!r}: expected local hostname:PID") from error
    for _ in range(15):
        if procfs.snapshot(pid) is None:
            return
        time.sleep(0.1)
    raise PluginError(f"process {pid}: expected Herdr teardown after workspace.closed")
