"""Real Codex native hooks against an isolated AI Memory server."""

from __future__ import annotations

import json
import os
import select
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

from e2e.registry import scenario
from e2e.sandbox import E2EFailure, Sandbox, require


class CodexAppServer:
    """Keep one real Codex backend alive across multiple native sessions."""

    def __init__(self, executable: str, sandbox: Sandbox, env: dict, label: str):
        log = (sandbox.logs / f"{label}.log").open("ab")
        self.process = subprocess.Popen(
            [executable, "app-server"], cwd=sandbox.repo,
            env={**sandbox.env, **env}, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=log,
        )
        sandbox.processes.append((self.process, log))
        self.buffer = b""
        self.request_id = 0
        self.call("initialize", {
            "clientInfo": {"name": "herdr_ai_memory_daemon_test", "version": "1.0"},
            "capabilities": {"experimentalApi": True},
        })
        self.send({"method": "initialized"})

    def send(self, message: dict) -> None:
        """Send one newline-delimited app-server protocol message."""
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def call(self, method: str, params: dict) -> dict:
        """Wait for the matching RPC response while consuming notifications."""
        self.request_id += 1
        request_id = self.request_id
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if b"\n" not in self.buffer:
                ready, _, _ = select.select(
                    [self.process.stdout], [], [], max(0, deadline - time.monotonic()),
                )
                require(ready, f"Codex RPC {method}: timed out")
                data = os.read(self.process.stdout.fileno(), 65536)
                require(data, f"Codex RPC {method}: unexpected EOF")
                self.buffer += data
                continue
            line, self.buffer = self.buffer.split(b"\n", 1)
            message = json.loads(line)
            if message.get("id") == request_id:
                require("error" not in message, f"Codex RPC {method}: {message}")
                return message["result"]
        raise E2EFailure(f"Codex RPC {method}: timed out")

    def start_session(self, cwd: Path) -> str:
        """Start a native thread and trigger SessionStart before any model call."""
        result = self.call("thread/start", {
            "cwd": str(cwd), "approvalPolicy": "never", "sandbox": "read-only",
        })
        session_id = result["thread"]["id"]
        # Codex delays SessionStart until the first turn. The sandbox provider
        # points to a closed loopback port, so no external model is contacted.
        self.call("turn/start", {
            "threadId": session_id,
            "input": [{"type": "text", "text": "Local hook verification."}],
        })
        return session_id

    def close(self) -> None:
        """Shut down the backend; Sandbox also owns cleanup on failure."""
        self.process.stdin.close()
        self.process.wait(timeout=10)
        self.process.stdout.close()


def install_recorded_hook(sandbox: Sandbox, executable: str) -> Path:
    """Install real native hooks and record SessionStart output unchanged."""
    sandbox.run(["ai-memory", "install-hooks", "--agent", "codex", "--apply"])
    hooks_path = sandbox.home / ".codex" / "hooks.json"
    hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
    session_hook = hooks["hooks"]["SessionStart"][0]["hooks"][0]
    native_command = shlex.split(session_hook["command"])
    evidence = sandbox.logs / "codex-hook-evidence.log"
    capture = sandbox.root / "capture-hook.py"
    capture.write_text(
        "import json, os, pathlib, subprocess, sys\n"
        "payload = sys.stdin.read()\n"
        f"result = subprocess.run({native_command!r}, input=payload, text=True, capture_output=True)\n"
        f"with pathlib.Path({str(evidence)!r}).open('a', encoding='utf-8') as log:\n"
        "    log.write(json.dumps({\n"
        "        'supplied_run': os.environ.get('AI_MEMORY_RUN_ID'),\n"
        "        'session': json.loads(payload).get('session_id'),\n"
        "        'stdout': result.stdout, 'stderr': result.stderr,\n"
        "        'returncode': result.returncode,\n"
        "    }) + '\\n')\n"
        "print(result.stdout, end='')\n"
        "raise SystemExit(result.returncode)\n",
        encoding="utf-8",
    )
    session_hook["command"] = shlex.join([sys.executable, str(capture)])
    hooks_path.write_text(json.dumps(hooks), encoding="utf-8")
    config_path = sandbox.home / ".codex" / "config.toml"
    config = (
        'model_provider = "hook-test"\n'
        '[model_providers.hook-test]\n'
        'name = "Isolated hook test"\n'
        'base_url = "http://127.0.0.1:9"\n'
        'wire_api = "responses"\n'
        'requires_openai_auth = false\n'
    )
    config_path.write_text(config, encoding="utf-8")
    metadata = CodexAppServer(executable, sandbox, {}, "codex-hook-discovery")
    listing = metadata.call("hooks/list", {"cwds": [str(sandbox.repo)]})
    discovered_hooks = listing["data"][0]["hooks"]
    require(discovered_hooks, "Codex did not discover the installed native hooks")
    for hook in discovered_hooks:
        require(Path(hook["sourcePath"]) == hooks_path, "unexpected Codex hook source")
        config += (
            f'\n[hooks.state.{json.dumps(hook["key"])}]\n'
            f'trusted_hash = {json.dumps(hook["currentHash"])}\n'
            'enabled = true\n'
        )
    metadata.close()
    config_path.write_text(config, encoding="utf-8")
    return evidence


def memory_request(sandbox: Sandbox, path: str, body: dict | None = None) -> dict:
    """Use the official lifecycle API in the throwaway local server."""
    request = urllib.request.Request(
        sandbox.env["AI_MEMORY_SERVER_URL"] + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def prepare_run(sandbox: Sandbox, name: str, *, new: bool) -> dict:
    """Prepare one managed run in the isolated checkout and operator scope."""
    return memory_request(sandbox, "/workstream/runs", {
        "workspace": "default", "project": "codex-daemon-test",
        "cwd": str(sandbox.repo), "repo_fingerprint": "codex-daemon-repository",
        "worktree_fingerprint": "codex-daemon-checkout", "agent": "codex",
        "lease_owner": f"{socket.gethostname()}:{os.getpid()}",
        "new_workstream" if new else "workstream": name,
    })


def finish_run(sandbox: Sandbox, run: dict, session_id: str, marker: str) -> None:
    """Save a distinct portable event and finish the fixture through HTTP."""
    memory_request(sandbox, f'/workstream/runs/{run["run_id"]}/finish', {
        "native_session_id": session_id,
        "events": [{
            "event_id": str(uuid.uuid4()), "agent": "codex",
            "native_session_id": session_id, "kind": "message", "role": "user",
            "content": marker, "metadata": {},
        }],
        "checkpoint": {}, "losses": [], "exit_code": 0,
    })


def wait_for_hook(sandbox: Sandbox, evidence: Path, session_id: str) -> dict:
    """Wait for the real hook associated with one native session ID."""
    def probe():
        if not evidence.exists():
            return None
        for line in evidence.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # The hook may still be writing its final log line.
            if record["session"] == session_id:
                return record
        return None
    return sandbox.wait_until(f"Codex SessionStart {session_id}", probe, timeout=15)


@scenario("codex-daemon-context")
def scenario_codex_daemon_context(sandbox: Sandbox) -> None:
    """Recover the correct context with a real Codex backend holding a stale run ID."""
    # Sandbox shadows codex with a fake; resolve the real host binary explicitly.
    host_path = sandbox.env["PATH"].split(os.pathsep, 1)[1]
    executable = shutil.which("codex", path=host_path)
    require(executable, "install Codex and use --sandbox native for this scenario")
    print(sandbox.run([executable, "--version"]).stdout.strip())
    print(sandbox.run(["ai-memory", "--version"]).stdout.strip())
    sandbox.init_repo()
    (sandbox.repo / ".ai-memory.toml").write_text(
        'workspace = "default"\nproject = "codex-daemon-test"\n', encoding="utf-8",
    )
    sandbox.start_ai_memory()
    evidence = install_recorded_hook(sandbox, executable)
    first = prepare_run(sandbox, "first", new=True)
    server = CodexAppServer(executable, sandbox, {
        "AI_MEMORY_RUN_ID": first["run_id"],
        "AI_MEMORY_WORKSTREAM_ID": first["workstream_id"],
    }, "codex-shared-backend")
    first_session = server.start_session(sandbox.repo)
    first_hook = wait_for_hook(sandbox, evidence, first_session)
    require(first_hook["returncode"] == 0, f"first hook failed: {first_hook}")
    status = memory_request(sandbox, f'/workstream/runs/{first["run_id"]}')
    require(status["context_delivered"], "first session did not receive its context")
    require(status["native_session_id"] == first_session, "first native session was not linked")
    finish_run(sandbox, first, first_session, "STALE-FIRST-CONTEXT")

    seed = prepare_run(sandbox, "second", new=True)
    finish_run(sandbox, seed, str(uuid.uuid4()), "CURRENT-SECOND-CONTEXT")
    second = prepare_run(sandbox, "second", new=False)
    second_session = server.start_session(sandbox.repo)
    second_hook = wait_for_hook(sandbox, evidence, second_session)
    require(second_session != first_session, "expected two distinct native sessions")
    require(second_hook["supplied_run"] == first["run_id"], "stale daemon identity was not reproduced")
    require(second_hook["returncode"] == 0, f"second hook failed: {second_hook}")
    status = memory_request(sandbox, f'/workstream/runs/{second["run_id"]}')
    require(status["context_delivered"], "stale daemon ID prevented delivery to the current run")
    require(status["native_session_id"] == second_session, "current run linked to the wrong native session")
    context = json.loads(second_hook["stdout"]).get("hookSpecificOutput", {}).get("additionalContext", "")
    require("CURRENT-SECOND-CONTEXT" in context, "current workstream context was not delivered")
    require("STALE-FIRST-CONTEXT" not in context, "previous workstream context leaked into the current session")
    memory_request(sandbox, f'/workstream/runs/{second["run_id"]}/cancel', {})
    server.close()
