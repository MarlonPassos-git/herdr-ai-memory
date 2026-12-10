"""Read Linux process identity and deliver signals through narrow interfaces."""

import os
import signal
import socket
from dataclasses import dataclass
from pathlib import Path

from .errors import PluginError


@dataclass(frozen=True)
class ProcessSnapshot:
    """Capture fields that defend against PID reuse and target drift.

    Usage example: ``ProcessSnapshot(1, 2, 1, "3", Path("/"), (), {})``.
    """

    pid: int
    parent_pid: int
    process_group: int
    start_ticks: str
    cwd: Path
    argv: tuple[str, ...]
    environment: dict[str, str]


@dataclass(frozen=True)
class _ProcessStat:
    state: bytes
    parent_pid: int
    process_group: int
    start_ticks: str


class ProcfsInspector:
    """Inspect Linux `/proc` and signal only validated process groups.

    Usage example: ``ProcfsInspector().snapshot(123)``.
    """

    def __init__(self, proc_root: Path = Path("/proc")):
        """Inject procfs root; example: ``ProcfsInspector(Path("/proc"))``."""
        self.proc_root = proc_root

    def snapshot(self, pid: int) -> ProcessSnapshot | None:
        """Return one immutable process snapshot, or None after exit.

        Usage example: ``inspector.snapshot(os.getpid())``.
        """
        directory = self.proc_root / str(pid)
        start_ticks = None
        try:
            stat = _process_stat(directory)
            # Zombie keeps proc directory briefly while protected files become unreadable.
            if stat.state == b"Z":
                return None
            start_ticks = stat.start_ticks
            argv = _nul_values(directory / "cmdline")
            environment = _environment_values(directory / "environ")
            cwd = directory.joinpath("cwd").resolve(strict=True)
            return ProcessSnapshot(pid, stat.parent_pid, stat.process_group, start_ticks, cwd, argv, environment)
        except (OSError, ValueError) as error:
            # A live process can lose its cwd or protected metadata independently of stat.
            exited = (isinstance(error, FileNotFoundError) if start_ticks is None
                      else not _same_live_identity(directory, start_ticks))
            if exited:
                return None
            raise PluginError(f"process {pid}: expected readable Linux /proc identity: {error}",
                              code="procfs_identity_unavailable") from error

    def descends_from(self, pid: int, ancestor: int) -> bool:
        """Check ancestry without accepting unreadable or cyclic chains.

        Usage example: ``inspector.descends_from(child, parent)``.
        """
        seen: set[int] = set()
        current = pid
        while current > 1 and current not in seen:
            if current == ancestor:
                return True
            seen.add(current)
            snapshot = self.snapshot(current)
            if snapshot is None:
                return False
            current = snapshot.parent_pid
        return current == ancestor

    def is_running(self, pid: int, start_ticks: str) -> bool:
        """Poll a certified identity without reading protected process metadata.

        Unknown stat data counts as running; this must not authorize signals.
        Usage example: ``inspector.is_running(snapshot.pid, snapshot.start_ticks)``.
        """
        return _same_live_identity(self.proc_root / str(pid), start_ticks)

    def signal_group(self, process_group: int, signal_number: int) -> None:
        """Signal one previously certified process group.

        Usage example: ``inspector.signal_group(123, signal.SIGTERM)``.
        """
        try:
            os.killpg(process_group, signal_number)
        except ProcessLookupError:
            return
        except OSError as error:
            message = f"process group {process_group}: expected signal {signal_number} delivery: {error}"
            raise PluginError(message) from error


def parse_local_lease_pid(lease_owner: str, hostnames: set[str] | None = None) -> int:
    """Return PID only for a lease owned by this host.

    Usage example: ``parse_local_lease_pid("host:123", {"host"}) == 123``.
    """
    local_names = ({socket.gethostname(), socket.gethostname().split(".")[0]}
                   if hostnames is None else hostnames)
    host, separator, raw_pid = lease_owner.rpartition(":")
    if not separator or host not in local_names:
        raise PluginError(f"lease owner {lease_owner!r}: expected local hostname:PID",
                          code="foreign_lease_owner")
    try:
        return int(raw_pid)
    except ValueError as error:
        raise PluginError(f"lease owner {lease_owner!r}: expected local hostname:PID",
                          code="invalid_lease_owner") from error


def _nul_values(path: Path) -> tuple[str, ...]:
    return tuple(value.decode(errors="replace") for value in path.read_bytes().split(b"\0") if value)


def _process_stat(directory: Path) -> _ProcessStat:
    content = (directory / "stat").read_bytes()
    pid, opening, rest = content.partition(b" (")
    # The command name can contain whitespace, parentheses, and non-UTF-8 bytes.
    _, closing, suffix = rest.rpartition(b") ")
    fields = suffix.split()
    if not opening or not closing or pid != directory.name.encode("ascii") or len(fields) < 20:
        raise ValueError("expected PID, parenthesized command name, and complete process identity in stat")

    # Fields 3–5 and 22 in proc_pid_stat(5), after the PID and command name.
    state, parent_pid, process_group = fields[:3]
    start_ticks = fields[19]
    if len(state) != 1 or not state.isalpha():
        raise ValueError("expected a single process state letter in stat")
    if not all(field.isdigit() for field in (parent_pid, process_group, start_ticks)):
        raise ValueError("expected decimal parent PID, process group, and start ticks in stat")
    return _ProcessStat(state, int(parent_pid), int(process_group), start_ticks.decode("ascii"))


def _same_live_identity(directory: Path, start_ticks: str) -> bool:
    try:
        current = _process_stat(directory)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return current.state != b"Z" and current.start_ticks == start_ticks


def _environment_values(path: Path) -> dict[str, str]:
    pairs = _nul_values(path)
    return {key: value for pair in pairs if "=" in pair for key, value in [pair.split("=", 1)]}


GRACEFUL_SIGNAL = signal.SIGTERM
FORCED_SIGNAL = signal.SIGKILL
