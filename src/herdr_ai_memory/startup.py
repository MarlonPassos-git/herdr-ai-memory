"""Rehydrate plugin-owned editor and managed-agent panes after cold restore."""

import os
import sys
from dataclasses import replace
from pathlib import Path

from .ai_memory_api import AiMemoryRunClient
from .codex_profiles import require_profiles
from .commands import HerdrClient, build_agent_command, report_launch
from .config import load_config
from .database import WorkstreamRepository
from .diagnostics import record_failure
from .errors import PluginError
from .lifecycle import RunTerminator
from .locking import file_lock
from .pane_actions import record_candidates
from .pane_readiness import (
    SHELL_READY_ATTEMPTS,
    _is_idle_shell,
    _require_pane,
    require_idle_pane,
)
from .processes import ProcfsInspector, parse_local_lease_pid
from .projects import ProjectSelectionRequired, record_scope, resolve_project_scope
from .registry import LaunchRecord, LaunchRegistry
from .sessions import checkout_lock_path, session_context
from .worktrees import require_checkout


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
        failures = restorer.restore_all(env)
        return 1 if failures else 0
    except (OSError, PluginError) as error:
        record_failure(env, "startup_restore", error)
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

    def restore_all(self, environment: dict[str, str] | None = None) -> list[str]:
        """Restore every safe record and return human-readable failures."""
        failures: list[str] = []
        for record in self.registry.all():
            if self.registry.session and record.herdr_session is None:
                print(f"herdr-ai-memory restore: {record.workstream_name}: unassigned legacy launch; "
                      "restore skipped until live session ownership can be certified", file=sys.stderr)
                continue
            try:
                with file_lock(checkout_lock_path(self.registry.path.parent, Path(record.checkout_root))):
                    current = self.registry.find(Path(record.checkout_root), record.workstream_name,
                                                 record.ai_memory_project_id)
                    if current is not None:
                        self.restore_record(current)
            except ProjectSelectionRequired as error:
                print(f"herdr-ai-memory restore: {record.workstream_name}: {error}", file=sys.stderr)
            except (OSError, PluginError) as error:
                message = f"{record.workstream_name}: {error}"
                failures.append(message)
                if environment is not None:
                    record_failure(environment, "startup_restore", error, workspace_id=record.workspace_id,
                                   pane_id=record.pane_id, workstream=record.workstream_name)
                print(f"herdr-ai-memory restore: {message}", file=sys.stderr)
        return failures

    def restore_record(self, record: LaunchRecord) -> None:
        """Reconcile one recorded launch while the caller holds its checkout lock.

        Unresolved project collisions are deferred; this method never prompts.
        """
        if self.registry.session and record.herdr_session != self.registry.session_id:
            raise PluginError("legacy launch: cannot certify session ownership during cold restore")
        checkout = Path(record.checkout_root)
        git = require_checkout(checkout, record.git_repository_id)
        panes = self.herdr.list_panes(record.workspace_id)
        _require_pane(panes, record.pane_id, checkout)
        editor_pane_id = record.editor_pane_id or self.herdr.neighbor(record.pane_id, "left")
        editor_pane = _require_pane(panes, editor_pane_id, checkout)
        if editor_pane_id != record.editor_pane_id:
            record = replace(record, editor_pane_id=editor_pane_id)
            self.registry.save(record)

        initial_info = self.herdr.process_info(record.pane_id)
        if _is_idle_shell(initial_info):
            self._resume_idle_agent(record, checkout, git, initial_info["shell_pid"])
        elif record.agent == "codex" and record.codex_profiles and record.codex_profiles.names:
            runs = record_candidates(record, self.repository.active_for_checkout(checkout))
            if len(runs) == 1:
                RunTerminator(self.herdr, self.procfs, self.api, self.registry).certify_live(record, runs[0])
                report_launch(self.herdr, record)
        editor_info = self.herdr.process_info(editor_pane_id)
        if _is_idle_shell(editor_info):
            require_idle_pane(self.herdr, record.workspace_id, editor_pane_id, checkout,
                              idle_attempts=SHELL_READY_ATTEMPTS, shell_pid=editor_info.get("shell_pid"))
            self.herdr.run(editor_pane["pane_id"], "nvim .")

    def _resume_idle_agent(self, record, checkout, git, shell_pid):
        repository_id = git.repository_id if git else None
        original = record
        if record.agent == "codex":
            require_profiles(record.codex_profiles)
        if record.ai_memory_workspace and record.ai_memory_project:
            scope = resolve_project_scope(record_scope(record, checkout), self.repository,
                                           self.registry.path.parent, interactive=False, api=self.api)
            if scope.project_id != record.ai_memory_project_id:
                record = replace(record, ai_memory_project_id=scope.project_id)
        self._release_stale_run(record, checkout)
        require_idle_pane(self.herdr, record.workspace_id, record.pane_id, checkout,
                          idle_attempts=SHELL_READY_ATTEMPTS, shell_pid=shell_pid,
                          repository_id=repository_id)
        record = replace(record, git_repository_id=repository_id, codex_resume_id=None)
        if record != original or record.ai_memory_project_id is not None:
            self.registry.save(record)
        command = build_agent_command(
            "resume", record.workstream_name, record.agent,
            workspace=record.ai_memory_workspace, project=record.ai_memory_project,
            project_id=record.ai_memory_project_id, linked_worktree=bool(git and git.linked),
            codex_profiles=record.codex_profiles,
        )
        self.herdr.run(record.pane_id, command)
        report_launch(self.herdr, record)

    def _release_stale_run(self, record: LaunchRecord, checkout: Path) -> None:
        if record.ai_memory_workspace and record.ai_memory_project:
            scope = record_scope(record, checkout)
            candidates = self.repository.list_for(scope)
        else:
            candidates = self.repository.active_for_checkout(checkout)
        rows = [row for row in candidates if row.name == record.workstream_name
                and (not record.ai_memory_workspace or row.workspace_name == record.ai_memory_workspace)]
        if record.ai_memory_project_id is not None and not rows:
            raise PluginError(f"workstream {record.workstream_name!r}: expected a workstream in the selected project; "
                              "open the picker to select or create one")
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
