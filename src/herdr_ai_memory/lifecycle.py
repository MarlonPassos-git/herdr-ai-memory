"""Fail-closed lifecycle orchestration for plugin-owned managed runs."""

from collections.abc import Callable
from pathlib import Path
import socket
import time

from .ai_memory_api import AiMemoryRunClient
from .errors import PluginError
from .models import ActiveRunIdentity, Workstream
from .processes import FORCED_SIGNAL, GRACEFUL_SIGNAL, ProcfsInspector, ProcessSnapshot
from .registry import LaunchRecord, LaunchRegistry


class RunTerminator:
    """Terminate one verified run and release it through AI Memory.

    Usage example: ``RunTerminator(herdr, procfs, api, registry).terminate(row, root, "w1")``.
    """

    def __init__(self, herdr, procfs: ProcfsInspector, api: AiMemoryRunClient, registry: LaunchRegistry,
                 sleeper: Callable[[float], None] = time.sleep, reporter: Callable[[str], None] = print):
        self.herdr = herdr
        self.procfs = procfs
        self.api = api
        self.registry = registry
        self.sleeper = sleeper
        self.reporter = reporter

    def terminate(self, workstream: Workstream, checkout: Path, workspace_id: str) -> None:
        """Terminate only a run whose launch and live identity both verify.

        Usage example: ``terminator.terminate(row, Path.cwd(), "w1")``.
        """
        identity = _require_active_identity(workstream)
        record = self._require_record(workstream, checkout, workspace_id)
        wrapper_pid = _local_owner_pid(identity.lease_owner)
        snapshot = self.procfs.snapshot(wrapper_pid)
        endpoint, token = None, None
        if snapshot is not None:
            endpoint, token = self._terminate_process(identity, record, snapshot)
        else:
            self.reporter("Processo ausente; liberando lease obsoleto…")
        self.api.cancel(identity, endpoint, token)
        self.registry.remove(checkout, workstream.name)
        self.reporter("Execução encerrada. Lista atualizada.")

    def _require_record(self, workstream: Workstream, checkout: Path, workspace_id: str) -> LaunchRecord:
        record = self.registry.find(checkout, workstream.name)
        expected = (workspace_id, workstream.latest_agent, str(checkout))
        actual = None if record is None else (record.workspace_id, record.agent, record.checkout_root)
        if actual != expected:
            raise PluginError(f"launch ownership {actual!r}: expected workspace, agent, checkout {expected!r}")
        return record

    def _terminate_process(self, identity: ActiveRunIdentity, record: LaunchRecord,
                           initial: ProcessSnapshot) -> tuple[str | None, str | None]:
        certificate = self._certify(identity, record, initial)
        self.reporter("Enviando interrupção graciosa…")
        self.herdr.interrupt(record.pane_id)
        if self._wait_for_exit(initial.pid, initial.start_ticks):
            return certificate
        self._escalate(identity, record, initial, GRACEFUL_SIGNAL, "SIGTERM")
        if self._wait_for_exit(initial.pid, initial.start_ticks):
            return certificate
        self._escalate(identity, record, initial, FORCED_SIGNAL, "SIGKILL")
        if not self._wait_for_exit(initial.pid, initial.start_ticks):
            raise PluginError(f"process {initial.pid}: expected exit after SIGKILL")
        return certificate

    def _certify(self, identity: ActiveRunIdentity, record: LaunchRecord,
                 wrapper: ProcessSnapshot) -> tuple[str | None, str | None]:
        _verify_wrapper(wrapper, identity, record)
        panes = self.herdr.list_panes(record.workspace_id)
        if not any(pane.get("pane_id") == record.pane_id for pane in panes):
            raise PluginError(f"pane {record.pane_id!r}: expected inside workspace {record.workspace_id!r}")
        info = self.herdr.process_info(record.pane_id)
        child = _verified_foreground_child(info, wrapper, identity, self.procfs)
        return child.environment.get("AI_MEMORY_HOOK_URL"), wrapper.environment.get("AI_MEMORY_AUTH_TOKEN")

    def _wait_for_exit(self, pid: int, start_ticks: str) -> bool:
        for _ in range(10):
            current = self.procfs.snapshot(pid)
            if current is None or current.start_ticks != start_ticks:
                return True
            self.sleeper(0.1)
        return False

    def _escalate(self, identity: ActiveRunIdentity, record: LaunchRecord,
                  initial: ProcessSnapshot, signal_number: int, label: str) -> None:
        current = self.procfs.snapshot(initial.pid)
        if current is None or current.start_ticks != initial.start_ticks:
            return
        self._certify(identity, record, current)
        self.reporter(f"Processo persistiu; enviando {label}…")
        self.procfs.signal_group(current.process_group, signal_number)


def _require_active_identity(workstream: Workstream) -> ActiveRunIdentity:
    if workstream.active_run is None:
        raise PluginError(f"workstream {workstream.name!r}: expected active managed-run identity")
    return workstream.active_run


def _local_owner_pid(lease_owner: str) -> int:
    host, separator, raw_pid = lease_owner.rpartition(":")
    if not separator or host not in {socket.gethostname(), socket.gethostname().split(".")[0]}:
        raise PluginError(f"lease owner {lease_owner!r}: expected local hostname:PID")
    try:
        return int(raw_pid)
    except ValueError as error:
        raise PluginError(f"lease owner {lease_owner!r}: expected local hostname:PID") from error


def _verify_wrapper(wrapper: ProcessSnapshot, identity: ActiveRunIdentity, record: LaunchRecord) -> None:
    expected_argv = ("run", "--workstream", record.workstream_name, identity.agent)
    joined = "\0".join(wrapper.argv)
    if not all(value in wrapper.argv for value in expected_argv) or "ai-memory" not in joined:
        raise PluginError(
            f"process {wrapper.pid} argv {wrapper.argv!r}: "
            f"expected ai-memory run for {record.workstream_name!r}",
        )
    if wrapper.cwd != identity.cwd.resolve() or wrapper.cwd != Path(record.checkout_root):
        raise PluginError(f"process {wrapper.pid} cwd {wrapper.cwd}: expected checkout {record.checkout_root}")
    if wrapper.process_group != wrapper.pid:
        raise PluginError(f"process group {wrapper.process_group}: expected wrapper PID {wrapper.pid}")


def _verified_foreground_child(info: dict, wrapper: ProcessSnapshot, identity: ActiveRunIdentity,
                               procfs: ProcfsInspector) -> ProcessSnapshot:
    if info.get("foreground_process_group_id") != wrapper.process_group:
        found_group = info.get("foreground_process_group_id")
        raise PluginError(f"foreground process group {found_group!r}: expected {wrapper.process_group}")
    shell_pid = info.get("shell_pid")
    if not isinstance(shell_pid, int) or not procfs.descends_from(wrapper.pid, shell_pid):
        raise PluginError(f"wrapper process {wrapper.pid}: expected descendant of pane shell {shell_pid!r}")
    candidates = [_matching_child(value, wrapper, identity, procfs) for value in info.get("foreground_processes", [])]
    matches = [value for value in candidates if value is not None]
    if len(matches) != 1:
        raise PluginError(f"foreground run matches {len(matches)}: expected exactly one verified agent")
    return matches[0]


def _matching_child(value: dict, wrapper: ProcessSnapshot, identity: ActiveRunIdentity,
                    procfs: ProcfsInspector) -> ProcessSnapshot | None:
    pid = value.get("pid")
    if not isinstance(pid, int) or not procfs.descends_from(pid, wrapper.pid):
        return None
    child = procfs.snapshot(pid)
    if child is None or child.process_group != wrapper.process_group:
        return None
    expected = (identity.run_id, identity.workstream_id)
    actual = (child.environment.get("AI_MEMORY_RUN_ID"), child.environment.get("AI_MEMORY_WORKSTREAM_ID"))
    return child if actual == expected else None
