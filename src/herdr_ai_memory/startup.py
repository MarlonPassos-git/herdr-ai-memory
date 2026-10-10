"""Rehydrate plugin-owned editor and managed-agent panes after cold restore."""

import os
from dataclasses import replace
from pathlib import Path
import sys

from .ai_memory_api import AiMemoryRunClient
from .commands import HerdrClient, build_agent_command
from .config import load_config
from .database import WorkstreamRepository
from .errors import PluginError
from .models import ProjectScope
from .processes import ProcfsInspector, parse_local_lease_pid
from .registry import LaunchRecord, LaunchRegistry
from .locking import file_lock
from .sessions import checkout_lock_path, session_context


def restore_startup(environment: dict[str, str] | None = None) -> int:
    """Restore idle panes recorded by this plugin after Herdr session restore.

    Usage example: ``restore_startup(dict(os.environ))``.
    """
    env = dict(os.environ) if environment is None else dict(environment)
    try:
        if env.get("HERDR_PLUGIN_EVENT") != "startup":
            found = env.get("HERDR_PLUGIN_EVENT")
            raise PluginError(f"plugin event {found!r}: expected 'startup'")
        raw_config_dir = env.get("HERDR_PLUGIN_CONFIG_DIR")
        if not raw_config_dir:
            raise PluginError(
                f"plugin config directory {raw_config_dir!r}: expected HERDR_PLUGIN_CONFIG_DIR",
            )
        config_dir = Path(raw_config_dir).resolve(strict=True)
        config = load_config(config_dir / "config.toml")
        herdr = env.get("HERDR_BIN_PATH", "herdr")
        session = session_context(herdr, env)
        client = HerdrClient(herdr, session=session, environment=env)
        registry = LaunchRegistry(config_dir / "launches.json", session)
        restorer = StartupRestorer(
            client, WorkstreamRepository(config.database_path),
            AiMemoryRunClient(environment=env, database_path=config.database_path),
            ProcfsInspector(), registry,
        )
        failures = restorer.restore_all()
        return 1 if failures else 0
    except (OSError, PluginError) as error:
        print(f"herdr-ai-memory restore: {error}", file=sys.stderr)
        return 1


class StartupRestorer:
    """Reconcile durable launch records against restored Herdr shell panes."""

    def __init__(self, herdr, repository, api, procfs, registry: LaunchRegistry):
        self.herdr = herdr
        self.repository = repository
        self.api = api
        self.procfs = procfs
        self.registry = registry

    def restore_all(self) -> list[str]:
        """Restore every safe record and return human-readable failures."""
        failures: list[str] = []
        for record in self.registry.all():
            if self.registry.session and record.herdr_session is None:
                print(f"herdr-ai-memory restore: {record.workstream_name}: unassigned legacy launch; "
                      "restore skipped until live session ownership can be certified", file=sys.stderr)
                continue
            try:
                with file_lock(checkout_lock_path(self.registry.path.parent, Path(record.checkout_root))):
                    current = self.registry.find(Path(record.checkout_root), record.workstream_name)
                    if current is not None:
                        self._restore(current)
            except (OSError, PluginError) as error:
                message = f"{record.workstream_name}: {error}"
                failures.append(message)
                print(f"herdr-ai-memory restore: {message}", file=sys.stderr)
        return failures

    def _restore(self, record: LaunchRecord) -> None:
        if self.registry.session and record.herdr_session != self.registry.session_id:
            raise PluginError("legacy launch: cannot certify session ownership during cold restore")
        checkout = Path(record.checkout_root).resolve(strict=True)
        panes = self.herdr.list_panes(record.workspace_id)
        agent_pane = _require_pane(panes, record.pane_id, checkout)
        editor_pane_id = record.editor_pane_id or self.herdr.neighbor(record.pane_id, "left")
        editor_pane = _require_pane(panes, editor_pane_id, checkout)
        if editor_pane_id != record.editor_pane_id:
            record = replace(record, editor_pane_id=editor_pane_id)
            self.registry.save(record)

        if _is_idle_shell(self.herdr.process_info(agent_pane["pane_id"])):
            self._release_stale_run(record, checkout)
            command = build_agent_command(
                "resume", record.workstream_name, record.agent,
                workspace=record.ai_memory_workspace, project=record.ai_memory_project,
            )
            self.herdr.run(agent_pane["pane_id"], command)
        if _is_idle_shell(self.herdr.process_info(editor_pane["pane_id"])):
            self.herdr.run(editor_pane["pane_id"], "nvim .")

    def _release_stale_run(self, record: LaunchRecord, checkout: Path) -> None:
        if record.ai_memory_workspace and record.ai_memory_project:
            scope = ProjectScope(record.ai_memory_workspace, record.ai_memory_project, checkout)
            candidates = self.repository.list_for(scope)
        else:
            candidates = self.repository.active_for_checkout(checkout)
        rows = [row for row in candidates if row.name == record.workstream_name
                and (not record.ai_memory_workspace or row.workspace_name == record.ai_memory_workspace)]
        if len(rows) > 1:
            raise PluginError(f"workstream {record.workstream_name!r}: expected one run identity before restore")
        if not rows or rows[0].active_run is None:
            return
        identity = rows[0].active_run
        wrapper_pid = parse_local_lease_pid(identity.lease_owner)
        if self.procfs.snapshot(wrapper_pid) is not None:
            raise PluginError(
                f"managed run process {wrapper_pid}: expected absent process before pane rehydration",
            )
        self.api.cancel(identity)


def _require_pane(panes: list[dict], pane_id: str, checkout: Path) -> dict:
    matches = [pane for pane in panes if pane.get("pane_id") == pane_id]
    if len(matches) != 1:
        raise PluginError(f"pane {pane_id!r}: expected exactly one pane in restored workspace")
    pane = matches[0]
    raw_cwd = pane.get("cwd")
    if not isinstance(raw_cwd, str) or not raw_cwd:
        raise PluginError(f"pane {pane_id!r} cwd {raw_cwd!r}: expected checkout path")
    try:
        pane_cwd = Path(raw_cwd).resolve(strict=True)
    except OSError as error:
        raise PluginError(f"pane {pane_id!r} cwd {raw_cwd!r}: expected existing path") from error
    if pane_cwd != checkout:
        raise PluginError(f"pane {pane_id!r} cwd {pane_cwd}: expected checkout {checkout}")
    return pane


def _is_idle_shell(process_info: dict) -> bool:
    shell_pid = process_info.get("shell_pid")
    foreground_group = process_info.get("foreground_process_group_id")
    foreground = process_info.get("foreground_processes")
    if not isinstance(shell_pid, int) or foreground_group not in {None, shell_pid}:
        return False
    if not isinstance(foreground, list):
        return False
    # Herdr 0.8 reports the interactive shell itself as the foreground process
    # of an idle pane; only that exact shell (or an empty list) means idle.
    return all(isinstance(entry, dict) and entry.get("pid") == shell_pid for entry in foreground)
