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
            if stat[2] == "Z":
                return None
            start_ticks = stat[21]
            argv = _nul_values(directory / "cmdline")
            environment = _environment_values(directory / "environ")
            cwd = directory.joinpath("cwd").resolve(strict=True)
            return ProcessSnapshot(pid, int(stat[3]), int(stat[4]), start_ticks,
                                   cwd, argv, environment)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, IndexError) as error:
            if start_ticks is not None and not _same_live_identity(directory, start_ticks):
                return None
            raise PluginError(f"process {pid}: expected readable Linux /proc identity: {error}") from error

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


def _process_stat(directory: Path) -> list[str]:
    """Read proc stat fields; example: ``_process_stat(Path('/proc/1'))``."""
    stat_path = directory / "stat"
    content = stat_path.read_text()
    return content.split()


def _same_live_identity(directory: Path, start_ticks: str) -> bool:
    try:
        current = _process_stat(directory)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if len(current) <= 21:
        return True
    return current[2] != "Z" and current[21] == start_ticks


def _environment_values(path: Path) -> dict[str, str]:
    pairs = _nul_values(path)
    return {key: value for pair in pairs if "=" in pair for key, value in [pair.split("=", 1)]}


GRACEFUL_SIGNAL = signal.SIGTERM
FORCED_SIGNAL = signal.SIGKILL
