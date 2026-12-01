"""Real controlling PTYs for external launcher and detach/reattach scenarios."""

import fcntl
import os
from pathlib import Path
import pty
import re
import select
import struct
import subprocess
import termios
import time

from e2e.sandbox import require


def _claim_terminal():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class TerminalClient:
    """Own one PTY client; closing it must leave the Herdr server alive."""

    def __init__(self, arguments: list[str], cwd: Path, environment: dict[str, str], log: Path,
                 *, columns: int = 140):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, columns, 0, 0))
        self.log = log
        self.output = bytearray()
        try:
            self.process = subprocess.Popen(arguments, cwd=cwd, env={**environment, "TERM": "xterm-256color"},
                                            stdin=slave, stdout=slave, stderr=slave,
                                            preexec_fn=_claim_terminal)
        finally:
            os.close(slave)

    def drain(self) -> str:
        """Capture available UI frames without blocking subsequent assertions."""
        while self.master is not None and select.select([self.master], [], [], 0)[0]:
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                break
            if not chunk:
                break
            self.output.extend(chunk)
        self.log.write_bytes(self.output)
        return self.output.decode(errors="replace")

    def detach(self) -> None:
        """Use Herdr's normal detach chord through the attached terminal."""
        deadline = time.monotonic() + 15
        while self.process.poll() is None and "\x1b[?2026l" not in self.drain() and time.monotonic() < deadline:
            time.sleep(0.05)
        os.write(self.master, b"\x02q")
        deadline = time.monotonic() + 15
        while self.process.poll() is None and time.monotonic() < deadline:
            self.drain()
            time.sleep(0.1)
        require(self.process.poll() == 0, f"terminal detach failed: {self.drain()[-1500:]}")

    def contains(self, text: str) -> bool:
        """Find UI text across ANSI styling and per-cell cursor positioning."""
        output = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", self.drain())
        output = re.sub(r"\x1b\][^\x1b\x07]*(?:\x07|\x1b\\)", "", output)
        return text in output

    def close(self) -> None:
        """Simulate closing the terminal, and clean up only its client on failure."""
        self.drain()
        if self.master is not None:
            os.close(self.master)
            self.master = None
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)
