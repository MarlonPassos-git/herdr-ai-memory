#!/usr/bin/env python3
"""Run opt-in end-to-end scenarios against real Herdr and AI Memory.

This suite is intentionally separate from ``scripts/run_tests.py``: it needs
the ``herdr`` and ``ai-memory`` binaries, a Linux PTY, and seconds per
scenario. Everything runs inside a throwaway sandbox (temporary HOME/XDG,
named Herdr session, ephemeral AI Memory port).

Usage examples:
    python3 scripts/run_e2e.py build
    python3 scripts/run_e2e.py list
    python3 scripts/run_e2e.py doctor
    python3 scripts/run_e2e.py doctor --sandbox native
    python3 scripts/run_e2e.py launch-smoke --keep
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "marlonpassos.herdr-ai-memory"
DEFAULT_IMAGE = "herdr-ai-memory-e2e:local"
DEFAULT_HERDR_VERSION = "0.8.2"
DEFAULT_AI_MEMORY_VERSION = "2.2.2"
BASE_ENV_KEYS = ("PATH", "TERM", "LANG", "LC_ALL", "SHELL")

FAKE_HARNESS = '''#!/usr/bin/env python3
"""Deterministic harness stand-in for the E2E sandbox.

Single-process on purpose: the plugin certifies exactly one foreground child
carrying AI_MEMORY_RUN_ID/WORKSTREAM_ID, so a shell wrapper spawning `sleep`
grandchildren would break the identity check. Records lifecycle events in
$E2E_HARNESS_LOG and stays alive until signalled.

E2E_HARNESS_MODE: stay (default, exits on INT/TERM) | stubborn (ignores
INT/TERM so the plugin must escalate) | exit (returns at once).
"""
import os
import signal
import sys
import time

mode = os.environ.get("E2E_HARNESS_MODE", "stay")
log_path = os.environ.get("E2E_HARNESS_LOG", "/dev/null")
agent = os.environ.get("HERDR_AGENT", "unknown")


def record(event: str, detail: str = "") -> None:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(f"{event}\\t{agent}\\t{detail}\\n")


if mode == "exit":
    record("exit", " ".join(sys.argv[1:]))
    raise SystemExit(0)

record("start", " ".join(sys.argv[1:]))


def handle(signum, _frame) -> None:
    record(signal.Signals(signum).name)
    if mode != "stubborn":
        raise SystemExit(0)


for name in ("SIGINT", "SIGTERM", "SIGHUP"):
    signal.signal(getattr(signal, name), handle)

print(f"E2E fake harness ready (mode={mode}): {' '.join(sys.argv[1:])}", flush=True)
while True:
    time.sleep(0.2)
'''

FAKE_FZF = '''#!/usr/bin/env python3
"""Deterministic fzf stand-in for the E2E sandbox.

Selects the row named by E2E_FZF_PICK (exact first tab-delimited field) or the
first non-sentinel row. Mirrors the --expect contract when requested. With
E2E_FZF_PICKS/E2E_FZF_KEYS (comma-separated) both the row and the key advance
per call through E2E_FZF_KEY_FILE, so composed flows can answer several
selectors; E2E_FZF_PICK is the fixed fallback.
"""
import os
import sys

lines = [line.rstrip("\\n") for line in sys.stdin if line.strip()]
want = os.environ.get("E2E_FZF_PICK", "")
key_file = os.environ.get("E2E_FZF_KEY_FILE", "")
keys = [value for value in os.environ.get("E2E_FZF_KEYS", "").split(",") if value]
picks = [value for value in os.environ.get("E2E_FZF_PICKS", "").split(",") if value]
index = 0
if key_file and os.path.exists(key_file):
    try:
        index = int(open(key_file, encoding="utf-8").read().strip() or "0")
    except ValueError:
        index = 0
if keys:
    key = keys[min(index, len(keys) - 1)]
else:
    key = "enter"
if picks:
    want = picks[min(index, len(picks) - 1)]
if key_file:
    with open(key_file, "w", encoding="utf-8") as handle:
        handle.write(str(index + 1))


def row_id(line: str) -> str:
    return line.split("\\t", 1)[0]


chosen = next((line for line in lines if want and row_id(line) == want), None)
if chosen is None:
    chosen = next((line for line in lines if not row_id(line).startswith("__")), None)
if chosen is None:
    chosen = lines[0] if lines else ""
if any(argument.startswith("--expect") for argument in sys.argv[1:]):
    print(key)
if chosen:
    print(chosen)
'''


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
        self.root = Path(tempfile.mkdtemp(prefix="herdr-ai-memory-e2e-"))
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
        """Return the named-session API socket inside the sandbox HOME."""
        return self.home / ".config" / "herdr" / "sessions" / self.session / "herdr.sock"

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
                print(line, file=sys.stderr)


SCENARIOS: dict[str, object] = {}


def scenario(name: str):
    """Register one scenario function; example: ``@scenario("doctor")``."""
    def register(function):
        SCENARIOS[name] = function
        return function
    return register


@scenario("doctor")
def scenario_doctor(sandbox: Sandbox) -> None:
    """Prove the sandbox carries working Herdr and AI Memory binaries."""
    herdr_version = sandbox.run(["herdr", "--version"]).stdout.strip()
    ai_memory_version = sandbox.run(["ai-memory", "--version"]).stdout.strip().splitlines()[0]
    print(f"tools: {herdr_version}; {ai_memory_version}")
    sandbox.start_ai_memory()
    sandbox.init_repo()
    sandbox.start_herdr()
    workspace_id, _tab_id, pane_id = sandbox.create_workspace("doctor")
    sandbox.run(["herdr", "pane", "run", pane_id, "printf DOCTOR-OK"])
    sandbox.run(["herdr", "pane", "wait-output", pane_id, "--match", "DOCTOR-OK", "--timeout", "10000"])
    panes = sandbox.list_panes(workspace_id)
    require(len(panes) == 1, f"expected one pane, found {len(panes)}")
    require(str(sandbox.database_path()).endswith("memory.sqlite"), "expected AI Memory SQLite path")


@scenario("launch-smoke")
def scenario_launch_smoke(sandbox: Sandbox) -> None:
    """Launch one existing workstream through the real picker, layout, and AI Memory."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "launch-smoke")


@scenario("terminate-smoke")
def scenario_terminate_smoke(sandbox: Sandbox) -> None:
    """Terminate an active managed run through the picker (x + confirmation)."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "terminate-smoke")

    active = sandbox.wait_until(
        "active managed run in SQLite",
        lambda: _run_with_state(sandbox, "active"),
        timeout=60,
    )
    wrapper_pid = int(active["lease_owner"].rpartition(":")[2])
    print(f"terminate-smoke: active lease {active['lease_owner']}")

    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")],
        cwd=sandbox.repo,
        env=picker_env(
            sandbox, fixture, E2E_FZF_PICK="smoke", E2E_FZF_KEYS="x,q",
            E2E_FZF_KEY_FILE=str(sandbox.root / "fzf-keys"),
        ),
        input="y\n",
        timeout=180,
    )

    sandbox.wait_until(
        "wrapper process exit",
        lambda: not Path(f"/proc/{wrapper_pid}").exists(),
        timeout=60,
    )
    final = sandbox.wait_until(
        "managed run no longer active",
        lambda: _run_without_state(sandbox, "active"),
        timeout=60,
    )
    require(not launch_registry_rows(sandbox, fixture), "expected launch registry cleared")
    harness_log = Path(sandbox.env["E2E_HARNESS_LOG"]).read_text(encoding="utf-8")
    require(
        any(line.startswith(("SIGINT", "SIGTERM")) for line in harness_log.splitlines()),
        f"expected interrupt evidence in harness log: {harness_log!r}",
    )
    print(f"terminate-smoke: run finalized as {final['state']}, registry cleared, interrupt delivered")


@scenario("terminate-stale")
def scenario_terminate_stale(sandbox: Sandbox) -> None:
    """Release an obsolete lease after the wrapper disappears without cleanup."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "terminate-stale")

    active = sandbox.wait_until(
        "active managed run in SQLite",
        lambda: _run_with_state(sandbox, "active"),
        timeout=60,
    )
    wrapper_pid = int(active["lease_owner"].rpartition(":")[2])
    os.killpg(wrapper_pid, signal.SIGKILL)
    sandbox.wait_until("wrapper after SIGKILL", lambda: not Path(f"/proc/{wrapper_pid}").exists(), timeout=30)
    print(f"terminate-stale: killed wrapper {wrapper_pid}, leaving the lease behind")

    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")],
        cwd=sandbox.repo,
        env=picker_env(
            sandbox, fixture, E2E_FZF_PICK="smoke", E2E_FZF_KEYS="x,q",
            E2E_FZF_KEY_FILE=str(sandbox.root / "fzf-keys"),
        ),
        input="y\n",
        timeout=180,
    )

    final = sandbox.wait_until(
        "obsolete lease released",
        lambda: _run_without_state(sandbox, "active"),
        timeout=60,
    )
    require(not launch_registry_rows(sandbox, fixture), "expected launch registry cleared")
    print(f"terminate-stale: obsolete lease released ({final['state']})")


@scenario("workspace-closed")
def scenario_workspace_closed(sandbox: Sandbox) -> None:
    """Close a workspace with an active run and verify hook lease recovery."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "workspace-closed")
    sandbox.wait_until("active managed run in SQLite", lambda: _run_with_state(sandbox, "active"), timeout=60)

    sandbox.run(["herdr", "workspace", "close", fixture.workspace_id], timeout=60)

    def workspace_gone() -> bool:
        rows = sandbox.run_json(["herdr", "workspace", "list"])["result"]["workspaces"]
        return all(row["workspace_id"] != fixture.workspace_id for row in rows)

    sandbox.wait_until("workspace removal", workspace_gone, timeout=30)
    final = sandbox.wait_until(
        "lease recovery after workspace.closed",
        lambda: _run_without_state(sandbox, "active"),
        timeout=60,
    )
    require(not launch_registry_rows(sandbox, fixture), "expected launch registry cleared")
    logs = sandbox.run_json([
        "herdr", "plugin", "log", "list", "--plugin", PLUGIN_ID, "--limit", "20",
    ])["result"]["logs"]
    hook_logs = [row for row in logs if row.get("event") == "workspace.closed"]
    require(hook_logs, f"expected workspace.closed hook log: {logs!r}")
    require(
        any(row.get("status") == "succeeded" for row in hook_logs),
        f"expected successful workspace.closed hook: {hook_logs!r}",
    )
    print(f"workspace-closed: hook recovered the lease ({final['state']}) and cleared the registry")


@scenario("startup-restore")
def scenario_startup_restore(sandbox: Sandbox) -> None:
    """Restart the Herdr server and verify startup rehydration of panes."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "startup-restore")
    sandbox.wait_until("active managed run in SQLite", lambda: _run_with_state(sandbox, "active"), timeout=60)

    sandbox.run(["herdr", "server", "stop"], check=False, timeout=30)
    sandbox.wait_until(
        "herdr server stop",
        lambda: "not running" in sandbox.run(["herdr", "status", "server"], check=False).stdout,
        timeout=30,
    )
    sandbox.start_herdr()

    panes = sandbox.wait_until(
        "restored hdl layout (three panes)",
        lambda: sandbox.list_panes(fixture.workspace_id)
        if len(sandbox.list_panes(fixture.workspace_id)) == 3 else None,
        timeout=60,
    )
    print(f"startup-restore: restored panes {[pane['pane_id'] for pane in panes]}")

    def successful_startup_log():
        logs = sandbox.run_json([
            "herdr", "plugin", "log", "list", "--plugin", PLUGIN_ID, "--limit", "20",
        ])["result"]["logs"]
        startup_logs = [row for row in logs if row.get("event") == "startup"]
        if any(row.get("status") == "failed" for row in startup_logs):
            raise E2EFailure(f"startup hook failed: {startup_logs!r}")
        if any(row.get("status") == "succeeded" for row in startup_logs):
            return startup_logs
        return None

    sandbox.wait_until("startup hook completion", successful_startup_log, timeout=60)

    harness_log = Path(sandbox.env["E2E_HARNESS_LOG"])

    def rehydrated_harness():
        if not harness_log.exists():
            return None
        starts = [line for line in harness_log.read_text(encoding="utf-8").splitlines()
                  if line.startswith("start")]
        return starts if len(starts) >= 2 else None

    sandbox.wait_until("rehydrated fake harness", rehydrated_harness, timeout=60)
    print("startup-restore: startup hook rehydrated editor and managed run")


@scenario("worktree")
def scenario_worktree(sandbox: Sandbox) -> None:
    """Create a real Git worktree and launch a new workstream on it."""
    fixture = prepare_launch_sandbox(sandbox)
    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")],
        cwd=sandbox.repo,
        env=picker_env(
            sandbox, fixture, E2E_FZF_PICK="__new__", E2E_FZF_KEYS="w,enter",
            E2E_FZF_KEY_FILE=str(sandbox.root / "fzf-keys"),
        ),
        input="feature\n\n",
        timeout=180,
    )

    def two_workspaces():
        rows = sandbox.run_json(["herdr", "workspace", "list"])["result"]["workspaces"]
        return rows if len(rows) == 2 else None

    workspaces = sandbox.wait_until("worktree workspace creation", two_workspaces, timeout=60)
    created = next(row for row in workspaces if row["workspace_id"] != fixture.workspace_id)
    sandbox.wait_until(
        "hdl layout on the worktree workspace",
        lambda: sandbox.list_panes(created["workspace_id"])
        if len(sandbox.list_panes(created["workspace_id"])) == 3 else None,
        timeout=60,
    )

    def feature_record():
        path = fixture.config_dir / "launches.json"
        if not path.exists():
            return None
        records = json.loads(path.read_text(encoding="utf-8"))
        return next((row for row in records if row["workstream_name"] == "feature"), None)

    record = sandbox.wait_until("feature launch registry record", feature_record, timeout=60)
    worktree_path = Path(record["checkout_root"]).resolve()
    require(worktree_path != sandbox.repo, f"expected a new checkout, got {worktree_path}")
    require(record["workspace_id"] == created["workspace_id"], f"registry workspace mismatch: {record!r}")

    listed = sandbox.run(["git", "-C", str(sandbox.repo), "worktree", "list", "--porcelain"]).stdout
    listed_roots = {Path(line.removeprefix("worktree ")).resolve()
                    for line in listed.splitlines() if line.startswith("worktree ")}
    require(worktree_path in listed_roots, f"expected {worktree_path} in {listed_roots!r}")

    harness_log = Path(sandbox.env["E2E_HARNESS_LOG"])

    def feature_harness():
        if not harness_log.exists():
            return None
        starts = [line for line in harness_log.read_text(encoding="utf-8").splitlines()
                  if line.startswith("start")]
        return starts if starts else None

    sandbox.wait_until("fake harness on the worktree", feature_harness, timeout=120)
    print(f"worktree: created {worktree_path} and launched 'feature' on it")


@scenario("switch-agent")
def scenario_switch_agent(sandbox: Sandbox) -> None:
    """Switch the managed harness through the action and its confirmation popup."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "switch-agent")
    sandbox.wait_until("active managed run in SQLite", lambda: _run_with_state(sandbox, "active"), timeout=60)

    sandbox.run(["herdr", "plugin", "action", "invoke", f"{PLUGIN_ID}.switch-agent"], timeout=30)
    wait_plugin_log(
        sandbox,
        lambda row: row.get("action_id") == "switch-agent" and row.get("status") == "succeeded",
        "switch-agent action log",
    )
    sandbox.close_popup()

    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-switch-agent-confirm")],
        cwd=sandbox.repo,
        env=picker_env(sandbox, fixture, E2E_FZF_PICK="claude", E2E_FZF_KEYS="enter"),
        input="y\n", timeout=180,
    )
    argv = wait_wrapper_argv(sandbox, "--workstream", "smoke", "claude", timeout=60)
    record = sandbox.wait_until(
        "registry agent change",
        lambda: next((row for row in launch_registry_rows(sandbox, fixture) if row["agent"] == "claude"), None),
        timeout=60,
    )
    print(f"switch-agent: {record['workstream_name']} now runs {record['agent']} ({' '.join(argv)})")


@scenario("restart-fresh")
def scenario_restart_fresh(sandbox: Sandbox) -> None:
    """Restart the managed run Fresh through the action and its confirmation popup."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "restart-fresh")
    sandbox.wait_until("active managed run in SQLite", lambda: _run_with_state(sandbox, "active"), timeout=60)

    sandbox.run(["herdr", "plugin", "action", "invoke", f"{PLUGIN_ID}.restart-codex-fresh"], timeout=30)
    wait_plugin_log(
        sandbox,
        lambda row: row.get("action_id") == "restart-codex-fresh" and row.get("status") == "succeeded",
        "restart-fresh action log",
    )
    sandbox.close_popup()

    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-restart-fresh-confirm")],
        cwd=sandbox.repo,
        env=picker_env(sandbox, fixture),
        input="y\n", timeout=180,
    )
    argv = wait_wrapper_argv(sandbox, "--workstream", "smoke", "--fresh", "codex", timeout=60)
    print(f"restart-fresh: relaunched with --fresh ({' '.join(argv)})")


@scenario("palette")
def scenario_palette(sandbox: Sandbox) -> None:
    """Run one enabled command from the command palette."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "palette")
    sandbox.wait_until("active managed run in SQLite", lambda: _run_with_state(sandbox, "active"), timeout=60)

    sandbox.run(["herdr", "plugin", "action", "invoke", f"{PLUGIN_ID}.command-palette"], timeout=30)
    wait_plugin_log(
        sandbox,
        lambda row: row.get("action_id") == "command-palette" and row.get("status") == "succeeded",
        "command-palette action log",
    )
    sandbox.close_popup()

    result = sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-palette")],
        cwd=sandbox.repo,
        env=picker_env(sandbox, fixture, E2E_FZF_PICK="restart-fresh-confirm", E2E_FZF_KEYS="enter"),
        input="y\n", timeout=180,
    )
    require(result.returncode == 0, f"palette exit {result.returncode}: {result.stderr.strip()}")
    argv = wait_wrapper_argv(sandbox, "--fresh", timeout=60)
    print(f"palette: dispatched restart-fresh ({' '.join(argv)})")


@scenario("close-workspace")
def scenario_close_workspace(sandbox: Sandbox) -> None:
    """Close the active workspace through the plugin close command."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "close-workspace")
    sandbox.wait_until("active managed run in SQLite", lambda: _run_with_state(sandbox, "active"), timeout=60)

    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-close-workspace")],
        cwd=sandbox.repo,
        env={
            "HERDR_ACTIVE_WORKSPACE_ID": fixture.workspace_id,
            "HERDR_ACTIVE_PANE_CWD": str(sandbox.repo),
        },
        timeout=180,
    )
    sandbox.wait_until(
        "workspace close",
        lambda: all(row["workspace_id"] != fixture.workspace_id
                    for row in sandbox.run_json(["herdr", "workspace", "list"])["result"]["workspaces"]),
        timeout=30,
    )
    final = sandbox.wait_until(
        "run finalization before close",
        lambda: _run_without_state(sandbox, "active"),
        timeout=60,
    )
    require(not launch_registry_rows(sandbox, fixture), "expected launch registry cleared")
    print(f"close-workspace: run finalized ({final['state']}) and workspace closed")


@scenario("picker-agent")
def scenario_picker_agent(sandbox: Sandbox) -> None:
    """Choose a different harness inside the picker before resuming."""
    fixture = prepare_launch_sandbox(sandbox)
    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")],
        cwd=sandbox.repo,
        env=picker_env(
            sandbox, fixture,
            E2E_FZF_PICKS="smoke,claude,smoke", E2E_FZF_KEYS="a,enter,enter",
            E2E_FZF_KEY_FILE=str(sandbox.root / "fzf-keys"),
        ),
        timeout=180,
    )
    argv = wait_wrapper_argv(sandbox, "--workstream", "smoke", "claude", timeout=60)
    record = sandbox.wait_until(
        "registry agent change",
        lambda: next((row for row in launch_registry_rows(sandbox, fixture) if row["agent"] == "claude"), None),
        timeout=60,
    )
    print(f"picker-agent: picker selected {record['agent']} ({' '.join(argv)})")


@scenario("picker-fresh")
def scenario_picker_fresh(sandbox: Sandbox) -> None:
    """Toggle Fresh off inside the picker and resume without --fresh."""
    fixture = prepare_launch_sandbox(sandbox)
    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")],
        cwd=sandbox.repo,
        env=picker_env(
            sandbox, fixture,
            E2E_FZF_PICKS="smoke,smoke", E2E_FZF_KEYS="f,enter",
            E2E_FZF_KEY_FILE=str(sandbox.root / "fzf-keys"),
        ),
        timeout=180,
    )
    argv = wait_wrapper_argv(sandbox, "--workstream", "smoke", "codex", timeout=60)
    require("--fresh" not in argv, f"expected Fresh OFF, got {' '.join(argv)}")
    print(f"picker-fresh: resumed without --fresh ({' '.join(argv)})")


@scenario("picker-new")
def scenario_picker_new(sandbox: Sandbox) -> None:
    """Create a new workstream in the current checkout through the picker."""
    fixture = prepare_launch_sandbox(sandbox)
    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")],
        cwd=sandbox.repo,
        env=picker_env(
            sandbox, fixture,
            E2E_FZF_PICKS="smoke", E2E_FZF_KEYS="n",
            E2E_FZF_KEY_FILE=str(sandbox.root / "fzf-keys"),
        ),
        input="extra\n", timeout=180,
    )
    sandbox.wait_until(
        "hdl layout after --new",
        lambda: sandbox.list_panes(fixture.workspace_id)
        if len(sandbox.list_panes(fixture.workspace_id)) == 3 else None,
        timeout=60,
    )
    registry_path = fixture.config_dir / "launches.json"

    def extra_record():
        if not registry_path.exists():
            return None
        rows = json.loads(registry_path.read_text(encoding="utf-8"))
        return next((row for row in rows if row["workstream_name"] == "extra"), None)

    sandbox.wait_until("extra launch registry record", extra_record, timeout=60)
    workstreams = json.loads(
        sandbox.run(["ai-memory", "workstreams", "--json"], cwd=sandbox.repo).stdout,
    )
    require(any(row["name"] == "extra" for row in workstreams), f"expected extra in {workstreams!r}")
    print("picker-new: created and launched 'extra' in the current checkout")


@scenario("actions-disabled")
def scenario_actions_disabled(sandbox: Sandbox) -> None:
    """Disabled pane actions fail closed and the palette lists nothing."""
    fixture = prepare_launch_sandbox(sandbox, actions_enabled=False)

    sandbox.run(["herdr", "plugin", "action", "invoke", f"{PLUGIN_ID}.switch-agent"], timeout=30)
    switch_log = wait_plugin_log(
        sandbox,
        lambda row: row.get("action_id") == "switch-agent" and row.get("status") == "failed",
        "disabled switch-agent log",
    )
    require(
        "switch_agent_action.enabled false" in switch_log.get("stderr", ""),
        f"expected disabled switch agent error: {switch_log!r}",
    )

    sandbox.run(["herdr", "plugin", "action", "invoke", f"{PLUGIN_ID}.restart-codex-fresh"], timeout=30)
    restart_log = wait_plugin_log(
        sandbox,
        lambda row: row.get("action_id") == "restart-codex-fresh" and row.get("status") == "failed",
        "disabled restart-fresh log",
    )
    require(
        "restart_fresh_action.enabled false" in restart_log.get("stderr", ""),
        f"expected disabled restart error: {restart_log!r}",
    )

    result = sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-palette")],
        cwd=sandbox.repo,
        env=picker_env(sandbox, fixture),
        timeout=60,
    )
    require(result.returncode == 0, f"palette exit {result.returncode}: {result.stderr.strip()}")
    require("Nenhum comando" in result.stdout, f"expected empty palette, got {result.stdout!r}")
    print("actions-disabled: actions failed closed and the palette listed no commands")


@scenario("install-local")
def scenario_install_local(sandbox: Sandbox) -> None:
    """Install and uninstall the local plugin wiring in an isolated HOME."""
    installer = ROOT / "scripts" / "install-local"
    result = sandbox.run([sys.executable, str(installer)], timeout=120)
    require(result.returncode == 0, f"install-local exit {result.returncode}: {result.stderr.strip()}")

    herdr_config = Path(sandbox.env["XDG_CONFIG_HOME"]) / "herdr" / "config.toml"
    content = herdr_config.read_text(encoding="utf-8")
    for marker in (
        "herdr-ai-memory: restart-fresh-action", "herdr-ai-memory: switch-agent-action",
        "herdr-ai-memory: command-palette-action", "prefix+f", "prefix+a", "prefix+m",
    ):
        require(marker in content, f"expected {marker!r} in {content!r}")

    entrypoints = Path(sandbox.env["HOME"]) / ".local" / "bin"
    for source in (
        ROOT / "bin" / "herdr-ai-memory",
        ROOT / "scripts" / "herdr-ai-memory-picker",
        ROOT / "scripts" / "herdr-ai-memory-restore",
    ):
        link = entrypoints / source.name
        require(link.is_symlink() and link.resolve() == source, f"expected {link} -> {source}")

    plugin_config = (Path(sandbox.env["XDG_CONFIG_HOME"]) / "herdr" / "plugins"
                     / "config" / PLUGIN_ID / "config.toml")
    require(plugin_config.is_file(), f"expected seeded plugin config at {plugin_config}")

    sandbox.start_herdr()
    listed = sandbox.run(["herdr", "plugin", "list"], check=False, timeout=30).stdout
    require(PLUGIN_ID in listed, f"expected linked {PLUGIN_ID} in {listed!r}")

    sandbox.run([sys.executable, str(installer), "uninstall"], timeout=120)
    require(not (entrypoints / "herdr-ai-memory").exists(), "expected entrypoints removed")
    require("prefix+f" not in herdr_config.read_text(encoding="utf-8"), "expected bindings removed")
    listed = sandbox.run(["herdr", "plugin", "list"], check=False, timeout=30).stdout
    require(PLUGIN_ID not in listed, f"expected {PLUGIN_ID} unlinked in {listed!r}")
    print("install-local: install and uninstall wiring verified")


@scenario("popup-smoke")
def scenario_popup_smoke(sandbox: Sandbox) -> None:
    """Open the real picker popup through the launcher entrypoint."""
    fixture = prepare_launch_sandbox(sandbox)
    launcher = ROOT / "bin" / "herdr-ai-memory"
    sandbox.run(
        [sys.executable, str(launcher), "--agent", "codex"],
        cwd=sandbox.repo,
        env={
            "HERDR_ENV": "1",
            "HERDR_PANE_ID": fixture.pane_id,
            "HERDR_TAB_ID": fixture.tab_id,
            "HERDR_WORKSPACE_ID": fixture.workspace_id,
            "HERDR_PLUGIN_CONFIG_DIR": str(fixture.config_dir),
            "E2E_FZF_PICK": "smoke",
        },
        timeout=120,
    )
    assert_launch_outcome(sandbox, fixture, "popup-smoke")


class LaunchFixture(NamedTuple):
    """Carry the prepared workspace coordinates across launch scenarios."""

    config_dir: Path
    workspace_id: str
    tab_id: str
    pane_id: str


def prepare_launch_sandbox(sandbox: Sandbox, *, actions_enabled: bool = True) -> LaunchFixture:
    """Prepare AI Memory, repo, plugin config, Herdr workspace, and a workstream."""
    sandbox.start_ai_memory()
    sandbox.init_repo()
    database_path = sandbox.database_path()

    sandbox.run(["herdr", "plugin", "link", str(ROOT)])
    config_dir = Path(sandbox.run(["herdr", "plugin", "config-dir", PLUGIN_ID]).stdout.strip())
    flag = "true" if actions_enabled else "false"
    (config_dir / "config.toml").write_text(
        f'database_path = "{database_path}"\n\n'
        f"[restart_fresh_action]\nenabled = {flag}\n\n"
        f"[switch_agent_action]\nenabled = {flag}\n\n"
        "[agent_selector]\n"
        'default = "codex"\nauto_detect = true\n',
        encoding="utf-8",
    )

    sandbox.start_herdr()

    # Reference workstream: the fake harness exits at once, finishing its run.
    sandbox.run(
        ["ai-memory", "run", "--new", "smoke", "--executable", str(sandbox.bin / "codex"), "codex"],
        cwd=sandbox.repo, env={"E2E_HARNESS_MODE": "exit"}, timeout=120,
    )
    workstreams = json.loads(
        sandbox.run(["ai-memory", "workstreams", "--json"], cwd=sandbox.repo).stdout,
    )
    require(any(row["name"] == "smoke" for row in workstreams), f"expected smoke workstream in {workstreams!r}")

    workspace_id, tab_id, pane_id = sandbox.create_workspace("smoke")
    return LaunchFixture(config_dir, workspace_id, tab_id, pane_id)


def assert_launch_outcome(sandbox: Sandbox, fixture: LaunchFixture, label: str) -> None:
    """Assert hdl layout, launch registry, and fake harness execution."""
    panes = sandbox.wait_until(
        "hdl layout (three panes)",
        lambda: sandbox.list_panes(fixture.workspace_id)
        if len(sandbox.list_panes(fixture.workspace_id)) == 3 else None,
        timeout=60,
    )
    print(f"{label}: layout panes {[pane['pane_id'] for pane in panes]}")

    registry_path = fixture.config_dir / "launches.json"

    def launch_record():
        if not registry_path.exists():
            return None
        records = json.loads(registry_path.read_text(encoding="utf-8"))
        return next((row for row in records if row["workstream_name"] == "smoke"), None)

    record = sandbox.wait_until("launch registry record", launch_record, timeout=60)
    require(record["workspace_id"] == fixture.workspace_id, f"registry workspace mismatch: {record!r}")
    require(record["checkout_root"] == str(sandbox.repo), f"registry checkout mismatch: {record!r}")

    harness_log = Path(sandbox.env["E2E_HARNESS_LOG"])
    sandbox.wait_until(
        "fake harness execution in the agent pane",
        lambda: harness_log.read_text(encoding="utf-8").strip() or None if harness_log.exists() else None,
        timeout=120,
    )

    def agent_pane_child():
        info = sandbox.run_json([
            "herdr", "pane", "process-info", "--pane", record["pane_id"],
        ])["result"]["process_info"]
        return len(info.get("foreground_processes", [])) >= 2 or None

    sandbox.wait_until("agent pane foreground child", agent_pane_child, timeout=60)
    print(f"{label}: layout, registry, workstream, and harness execution verified")


def picker_env(sandbox: Sandbox, fixture: LaunchFixture, **extra: str) -> dict[str, str]:
    """Return the exact environment the popup injects into the picker."""
    env = {
        "HERDR_PLUGIN_CONFIG_DIR": str(fixture.config_dir),
        "HERDR_AI_MEMORY_SOURCE_PANE": fixture.pane_id,
        "HERDR_AI_MEMORY_SOURCE_TAB": fixture.tab_id,
        "HERDR_AI_MEMORY_SOURCE_WORKSPACE": fixture.workspace_id,
        "HERDR_AI_MEMORY_SOURCE_CWD": str(sandbox.repo),
        "HERDR_AI_MEMORY_AGENT": "codex",
    }
    env.update(extra)
    return env


def launch_picker(sandbox: Sandbox, fixture: LaunchFixture, **extra: str) -> None:
    """Run the real picker against the prepared sandbox."""
    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")],
        cwd=sandbox.repo,
        env=picker_env(sandbox, fixture, E2E_FZF_PICK="smoke", **extra),
        timeout=120,
    )


def active_run_row(sandbox: Sandbox) -> dict | None:
    """Read the newest managed run for the smoke workstream from the sandbox SQLite."""
    connection = sqlite3.connect(f"file:{sandbox.database_path()}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT r.lease_owner, r.state FROM managed_runs r "
            "JOIN workstreams w ON w.id = r.workstream_id "
            "WHERE w.name = 'smoke' ORDER BY r.started_at DESC LIMIT 1",
        ).fetchone()
    finally:
        connection.close()
    return None if row is None else {"lease_owner": str(row[0]), "state": str(row[1])}


def _run_with_state(sandbox: Sandbox, state: str) -> dict | None:
    row = active_run_row(sandbox)
    return row if row is not None and row["state"] == state else None


def _run_without_state(sandbox: Sandbox, state: str) -> dict | None:
    row = active_run_row(sandbox)
    return row if row is not None and row["state"] != state else None


def launch_registry_rows(sandbox: Sandbox, fixture: LaunchFixture) -> list[dict]:
    """Return current plugin launch records for the smoke workstream."""
    path = fixture.config_dir / "launches.json"
    if not path.exists():
        return []
    return [
        row for row in json.loads(path.read_text(encoding="utf-8"))
        if row["workstream_name"] == "smoke"
    ]


def plugin_logs(sandbox: Sandbox, limit: int = 20) -> list[dict]:
    """Return recent Herdr plugin command logs from the sandbox server."""
    return sandbox.run_json([
        "herdr", "plugin", "log", "list", "--plugin", PLUGIN_ID, "--limit", str(limit),
    ])["result"]["logs"]


def wait_plugin_log(sandbox: Sandbox, predicate, description: str, timeout: float = 60) -> dict:
    """Wait for one plugin command log row matching the predicate."""
    def probe():
        for row in plugin_logs(sandbox):
            if predicate(row):
                return row
        return None

    return sandbox.wait_until(description, probe, timeout=timeout)


def wrapper_argv(sandbox: Sandbox) -> tuple[str, ...] | None:
    """Return the active managed-run wrapper argv from /proc, or None."""
    row = active_run_row(sandbox)
    if row is None:
        return None
    pid = int(row["lease_owner"].rpartition(":")[2])
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return tuple(part.decode(errors="replace") for part in raw.split(b"\0") if part)


def wait_wrapper_argv(sandbox: Sandbox, *expected: str, timeout: float = 60) -> tuple[str, ...]:
    """Wait until the active wrapper argv contains every expected argument."""
    def probe():
        argv = wrapper_argv(sandbox)
        if argv is not None and all(value in argv for value in expected):
            return argv
        return None

    return sandbox.wait_until(f"wrapper argv {expected!r}", probe, timeout=timeout)


def build_image(args: argparse.Namespace) -> int:
    """Build the sandbox image with pinned binary versions."""
    command = [
        "docker", "build",
        "-f", str(ROOT / "docker" / "e2e" / "Dockerfile"),
        "--build-arg", f"HERDR_VERSION={args.herdr_version}",
        "--build-arg", f"AI_MEMORY_VERSION={args.ai_memory_version}",
        "-t", args.image,
        str(ROOT / "docker" / "e2e"),
    ]
    return subprocess.run(command, check=False).returncode


def ensure_image(image: str) -> None:
    """Fail with actionable guidance when the sandbox image is missing."""
    probe = subprocess.run(
        ["docker", "image", "inspect", image], check=False, capture_output=True, text=True,
    )
    if probe.returncode != 0:
        raise E2EFailure(
            f"docker image {image!r} not found: run `python3 scripts/run_e2e.py build` first",
        )


def run_in_docker(args: argparse.Namespace) -> int:
    """Run one scenario inside a fresh container from the sandbox image."""
    name = f"herdr-ai-memory-e2e-{uuid.uuid4().hex[:8]}"
    command = [
        "docker", "run", "--name", name, "--init",
        "-v", f"{ROOT}:/plugin:ro",
        "-e", f"E2E_KEEP={'1' if args.keep else '0'}",
        args.image,
        "python3", "/plugin/scripts/run_e2e.py", args.command, "--worker",
    ]
    print(f"docker run {name} ({args.image})")
    try:
        return subprocess.run(command, check=False, timeout=args.timeout).returncode
    except subprocess.TimeoutExpired:
        print(f"FAIL: scenario {args.command} timed out after {args.timeout}s", file=sys.stderr)
        return 1
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)


def run_in_native(args: argparse.Namespace) -> int:
    """Run one scenario directly on the host with a sandboxed HOME."""
    command = [sys.executable, str(Path(__file__)), args.command, "--worker"]
    if args.keep:
        command.append("--keep")
    return subprocess.run(command, check=False, timeout=args.timeout).returncode


def run_worker(args: argparse.Namespace) -> int:
    """Execute one scenario inside the sandbox (container or host)."""
    scenario_function = SCENARIOS[args.command]
    keep = args.keep or os.environ.get("E2E_KEEP") == "1"
    sandbox = Sandbox(keep=keep)
    started = time.monotonic()
    try:
        scenario_function(sandbox)
    except Exception as error:  # noqa: BLE001 - report any scenario failure as FAIL
        print(f"FAIL: {args.command}: {error}", file=sys.stderr)
        sandbox.dump_logs()
        return 1
    finally:
        sandbox.cleanup()
    print(f"PASS: {args.command} in {time.monotonic() - started:.1f}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch host or worker execution."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--sandbox", choices=("docker", "native"), default="docker")
    common.add_argument("--image", default=DEFAULT_IMAGE)
    common.add_argument("--keep", action="store_true")
    common.add_argument("--timeout", type=float, default=300)
    common.add_argument("--herdr-version", default=DEFAULT_HERDR_VERSION)
    common.add_argument("--ai-memory-version", default=DEFAULT_AI_MEMORY_VERSION)
    common.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        prog="run_e2e.py",
        description="Opt-in end-to-end scenarios for the Herdr AI Memory plugin.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("build", parents=[common], help="build the sandbox image")
    subparsers.add_parser("list", parents=[common], help="list available scenarios")
    for name in SCENARIOS:
        subparsers.add_parser(name, parents=[common], help=SCENARIOS[name].__doc__)
    args = parser.parse_args(argv)

    if args.command == "build":
        return build_image(args)
    if args.command == "list":
        for name, function in SCENARIOS.items():
            print(f"{name}: {(function.__doc__ or '').strip().splitlines()[0]}")
        return 0
    if args.worker:
        return run_worker(args)
    if args.sandbox == "docker":
        try:
            ensure_image(args.image)
        except E2EFailure as error:
            print(f"FAIL: {error}", file=sys.stderr)
            return 1
        return run_in_docker(args)
    return run_in_native(args)


if __name__ == "__main__":
    raise SystemExit(main())
