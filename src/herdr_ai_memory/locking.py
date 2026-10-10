"""Bounded Linux file locks shared by plugin processes."""

from contextlib import contextmanager
import fcntl
from pathlib import Path
import time

from .errors import PluginError


@contextmanager
def file_lock(path: Path, timeout: float = 30):
    """Serialize cooperating processes without locking replaceable data files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise PluginError(f"lock {path}: timed out after {timeout}s")
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
