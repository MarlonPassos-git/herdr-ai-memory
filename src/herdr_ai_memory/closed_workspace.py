"""Recover orphan leases after Herdr has already closed a workspace."""

import json
import os
from pathlib import Path
import sys
import time

from .ai_memory_api import AiMemoryRunClient
from .config import load_config
from .database import WorkstreamRepository
from .diagnostics import record_failure
from .errors import PluginError
from .processes import ProcfsInspector, parse_local_lease_pid
from .registry import LaunchRecord, LaunchRegistry
from .projects import record_scope
from .scope import resolve_scope
from .locking import file_lock
from .sessions import checkout_lock_path, session_context


def handle_workspace_closed(environment: dict[str, str] | None = None) -> int:
    """Recover leases only after an official post-teardown close event.

    Usage example: ``handle_workspace_closed(dict(os.environ))``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    workspace_id = None
    try:
        workspace_id = _closed_workspace_id(env)
        config_dir = Path(env["HERDR_PLUGIN_CONFIG_DIR"])
        config = load_config(config_dir / "config.toml")
        registry = LaunchRegistry(config_dir / "launches.json",
                                  session_context(env.get("HERDR_BIN_PATH", "herdr"), env))
        return _release_workspace_records(workspace_id, config.database_path, registry, env)
    except (KeyError, OSError, PluginError) as error:
        record_failure(env, "workspace_closed", error, workspace_id=workspace_id)
        print(f"herdr-ai-memory lease recovery hook: {error}", file=sys.stderr)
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
    event_data = payload.get("data")
    valid_envelope = payload.get("event") == "workspace_closed" and isinstance(event_data, dict)
    if not valid_envelope or event_data.get("type") != "workspace_closed":
        raise PluginError(f"Herdr event payload {payload!r}: expected workspace_closed data envelope")
    workspace_id = event_data.get("workspace_id")
    if not isinstance(workspace_id, str) or not workspace_id:
        raise PluginError(f"Herdr workspace id {workspace_id!r}: expected non-empty string")
    return workspace_id


def _release_workspace_records(workspace_id: str, database_path: Path, registry: LaunchRegistry,
                               environment: dict[str, str]) -> int:
    failures = 0
    for record in registry.for_workspace(workspace_id):
        try:
            with file_lock(checkout_lock_path(registry.path.parent, Path(record.checkout_root))):
                current = registry.find(Path(record.checkout_root), record.workstream_name,
                                         record.ai_memory_project_id)
                if current is not None and current.workspace_id == workspace_id:
                    _release_record(current, database_path, registry, environment)
        except PluginError as error:
            failures += 1
            record_failure(environment, "workspace_closed", error, workspace_id=workspace_id,
                           pane_id=record.pane_id, workstream=record.workstream_name)
            print(f"herdr-ai-memory lease recovery hook: {error}", file=sys.stderr)
    return 1 if failures else 0


def _release_record(record: LaunchRecord, database_path: Path, registry: LaunchRegistry,
                    environment: dict[str, str]) -> None:
    checkout = Path(record.checkout_root).resolve(strict=True)
    if registry.session and record.herdr_session != registry.session_id:
        raise PluginError("legacy launch: cannot certify session after workspace teardown")
    scope = (record_scope(record, checkout)
             if record.ai_memory_workspace and record.ai_memory_project else resolve_scope(checkout))
    rows = WorkstreamRepository(database_path).list_for(scope)
    workstream = next((item for item in rows if item.name == record.workstream_name), None)
    if workstream is None or workstream.active_run is None:
        registry.remove(checkout, record.workstream_name, record.ai_memory_project_id)
        return
    _wait_for_herdr_teardown(workstream.active_run.lease_owner, ProcfsInspector())
    AiMemoryRunClient(environment, database_path=database_path).cancel(workstream.active_run)
    registry.remove(checkout, record.workstream_name, record.ai_memory_project_id)


def _wait_for_herdr_teardown(lease_owner: str, procfs: ProcfsInspector) -> None:
    pid = parse_local_lease_pid(lease_owner)
    for _ in range(15):
        if procfs.snapshot(pid) is None:
            return
        time.sleep(0.1)
    raise PluginError(f"process {pid}: expected Herdr teardown after workspace.closed")
