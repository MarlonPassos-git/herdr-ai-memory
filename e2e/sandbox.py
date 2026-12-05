"""Throwaway HOME/XDG sandbox with real Herdr and AI Memory."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from e2e.config import BASE_ENV_KEYS, ROOT
from e2e.fakes import FAKE_FZF, FAKE_HARNESS


class E2EFailure(RuntimeError):
    """Report one failed scenario precondition or assertion."""


def require(condition: object, message: str) -> None:
    """Raise E2EFailure when a scenario assertion is false.

    Usage example: ``require(len(panes) == 3, "expected hdl layout")``.
    """
    if not condition:
        raise E2EFailure(message)


def free_port() -> int:
    """Return one currently free loopback port.

    Usage example: ``port = free_port()``.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Sandbox:
    """Own one throwaway HOME/XDG tree, Herdr session, and AI Memory server.

    Usage example: ``Sandbox(keep=False).start_herdr()``.
    """

    def __init__(self, keep: bool = False):
        """Create directories, fakes, and the isolated environment."""
        self.keep = keep
        # Named sessions also have a longer control socket. Keep the complete
        # throwaway path below Linux's AF_UNIX sun_path limit.
        self.root = Path(tempfile.mkdtemp(prefix="ham-e2e-"))
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.repo = self.root / "repo"
        self.logs = self.root / "logs"
        for directory in (self.home, self.bin, self.repo, self.logs):
            directory.mkdir(parents=True, exist_ok=True)
        self.session = f"e2e-{uuid.uuid4().hex[:8]}"
        self.port = free_port()
        base = {key: value for key, value in os.environ.items() if key in BASE_ENV_KEYS}
        self.env = {
            **base,
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_DATA_HOME": str(self.home / ".local" / "share"),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
            "HERDR_SESSION": self.session,
            "HERDR_BIN_PATH": shutil.which("herdr") or "herdr",
            "PATH": f"{self.bin}:{base.get('PATH', '')}",
            "AI_MEMORY_BIND": f"127.0.0.1:{self.port}",
            "AI_MEMORY_SERVER_URL": f"http://127.0.0.1:{self.port}",
            "E2E_HARNESS_LOG": str(self.logs / "harness.log"),
        }
        self.processes: list[tuple[subprocess.Popen, object]] = []
        self._write_fakes()
        self._write_entrypoints()

    def _write_fakes(self) -> None:
        for harness in ("codex", "claude"):
            path = self.bin / harness
            path.write_text(FAKE_HARNESS, encoding="utf-8")
            path.chmod(0o755)
        selector = self.bin / "fzf"
        selector.write_text(FAKE_FZF, encoding="utf-8")
        selector.chmod(0o755)

    def _write_entrypoints(self) -> None:
        """Expose plugin entrypoints on the sandbox PATH as portable wrappers."""
        sources = [ROOT / "bin" / "herdr-ai-memory", *sorted((ROOT / "scripts").glob("herdr-ai-memory-*"))]
        for source in sources:
            if not source.is_file():
                continue
            wrapper = self.bin / source.name
            wrapper.write_text(
                f'#!/bin/sh\nexec python3 {shlex.quote(str(source))} "$@"\n', encoding="utf-8",
            )
            wrapper.chmod(0o755)

    def run(self, arguments: list, *, cwd: Path | None = None, env: dict | None = None,
            timeout: float = 60, check: bool = True,
            input: str | None = None) -> subprocess.CompletedProcess[str]:
        """Run one sandbox-scoped command and capture text output."""
        merged = {**self.env, **(env or {})}
        try:
            result = subprocess.run(
                [str(argument) for argument in arguments],
                cwd=str(cwd) if cwd else None, env=merged, capture_output=True,
                text=True, timeout=timeout, input=input,
            )
        except subprocess.TimeoutExpired as error:
            raise E2EFailure(f"command {arguments!r}: timed out after {timeout}s") from error
        if check and result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise E2EFailure(f"command {arguments!r} failed ({result.returncode}): {detail}")
        return result

    def run_json(self, arguments: list, **kwargs) -> dict:
        """Run one command that must print a JSON object."""
        result = self.run(arguments, **kwargs)
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise E2EFailure(f"command {arguments!r}: expected JSON, got {result.stdout[:200]!r}") from error

    def spawn(self, arguments: list, *, log_name: str, cwd: Path | None = None,
              env: dict | None = None) -> subprocess.Popen:
        """Start one background process writing to a named sandbox log."""
        handle = (self.logs / log_name).open("ab")
        merged = {**self.env, **(env or {})}
        process = subprocess.Popen(
            [str(argument) for argument in arguments],
            cwd=str(cwd) if cwd else None, env=merged, stdout=handle,
            stderr=subprocess.STDOUT, start_new_session=True,
        )
        self.processes.append((process, handle))
        return process

    def wait_until(self, description: str, probe, timeout: float = 30) -> object:
        """Poll a probe with a deadline; raise E2EFailure with the last error."""
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                value = probe()
                if value:
                    return value
            except (E2EFailure, OSError, subprocess.SubprocessError) as error:
                last_error = error
            time.sleep(0.1)
        detail = f": {last_error}" if last_error else ""
        raise E2EFailure(f"timed out waiting for {description}{detail}")

    def start_ai_memory(self) -> None:
        """Initialise the isolated data dir and serve it over loopback."""
        self.run(["ai-memory", "init"], timeout=60)
        config_path = Path(self.env["XDG_DATA_HOME"]) / "ai-memory" / "config.toml"
        config = config_path.read_text(encoding="utf-8")
        if "embedding_provider" not in config:
            config_path.write_text(
                config.rstrip() + '\n\n# E2E sandbox: skip the one-time embedding model download.\n'
                'embedding_provider = "none"\n',
                encoding="utf-8",
            )
        self.spawn(
            ["ai-memory", "serve", "--transport", "http", "--bind", f"127.0.0.1:{self.port}"],
            log_name="ai-memory-serve.log",
        )
        url = f"{self.env['AI_MEMORY_SERVER_URL']}/workstream/runs/e2e-probe"

        def probe() -> bool:
            try:
                urllib.request.urlopen(url, timeout=2)
                return True
            except urllib.error.HTTPError:
                return True
            except (urllib.error.URLError, TimeoutError, OSError):
                return False

        self.wait_until("AI Memory HTTP endpoint", probe, timeout=60)

    def database_path(self) -> Path:
        """Return the SQLite path reported by the isolated AI Memory server."""
        status = self.run(["ai-memory", "status"], timeout=30).stdout
        match = re.search(r"^\s+db:\s+(\S+)", status, re.MULTILINE)
        require(match is not None, f"ai-memory status: expected db path in {status!r}")
        return Path(match.group(1))

    def start_herdr(self) -> None:
        """Serve the isolated named Herdr session and wait for readiness."""
        self.spawn(["herdr", "server"], log_name="herdr-server.log")
        self.wait_until(
            "herdr server",
            lambda: "running" in self.run(["herdr", "status", "server"], check=False).stdout,
            timeout=60,
        )

    def init_repo(self) -> None:
        """Create one real Git checkout with a commit."""
        self.run(["git", "init", "-q", str(self.repo)])
        self.run(["git", "-C", str(self.repo), "config", "user.email", "e2e@example.com"])
        self.run(["git", "-C", str(self.repo), "config", "user.name", "e2e"])
        (self.repo / "README.md").write_text("# e2e fixture\n", encoding="utf-8")
        self.run(["git", "-C", str(self.repo), "add", "README.md"])
        self.run(["git", "-C", str(self.repo), "commit", "-qm", "init"])

    def create_workspace(self, label: str) -> tuple[str, str, str]:
        """Create one real workspace and return workspace, tab, and root pane ids."""
        response = self.run_json([
            "herdr", "workspace", "create", "--cwd", str(self.repo),
            "--label", label, "--no-focus",
        ])
        result = response["result"]
        return (
            result["workspace"]["workspace_id"],
            result["tab"]["tab_id"],
            result["root_pane"]["pane_id"],
        )

    def list_panes(self, workspace_id: str) -> list[dict]:
        """Return panes from one explicit workspace."""
        return self.run_json(["herdr", "pane", "list", "--workspace", workspace_id])["result"]["panes"]

    def socket_path(self) -> Path:
        """Discover the API socket for either the default or a named session."""
        rows = self.run_json(["herdr", "session", "list", "--json"])["sessions"]
        matches = [row for row in rows if row["name"] == self.session]
        require(len(matches) == 1, f"expected one session named {self.session!r}: {rows!r}")
        return Path(matches[0]["socket_path"])

    def close_popup(self) -> dict | None:
        """Close the active Herdr popup through the raw socket API, if any."""
        payload = json.dumps({"id": "e2e-popup-close", "method": "popup.close", "params": {}}) + "\n"
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(5)
                client.connect(str(self.socket_path()))
                client.sendall(payload.encode("utf-8"))
                buffer = b""
                while b"\n" not in buffer:
                    chunk = client.recv(65536)
                    if not chunk:
                        break
                    buffer += chunk
        except OSError:
            return None
        line = buffer.split(b"\n", 1)[0]
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return None

    def cleanup(self) -> None:
        """Stop servers, signal children, and drop the sandbox unless kept."""
        try:
            self.run(["herdr", "server", "stop"], check=False, timeout=15)
        except E2EFailure:
            pass
        for process, handle in self.processes:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            handle.close()
        if self.keep:
            print(f"sandbox preserved at {self.root}")
        else:
            shutil.rmtree(self.root, ignore_errors=True)

    def dump_logs(self) -> None:
        """Print the tail of every sandbox log for failure diagnosis."""
        for path in sorted(self.logs.glob("*.log")):
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            print(f"--- {path.name} (last {min(len(lines), 30)} lines) ---", file=sys.stderr)
            for line in lines[-30:]:
                print(line if len(line) < 2000 else "…" + line[-1000:], file=sys.stderr)
