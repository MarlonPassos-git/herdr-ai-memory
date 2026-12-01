"""Real Codex native hooks against an isolated AI Memory server."""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import select
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
from threading import Thread
import time
from urllib.parse import urlencode
import urllib.request
import uuid
from pathlib import Path

from e2e.registry import scenario
from e2e.sandbox import E2EFailure, Sandbox, require
from e2e.config import ROOT
from e2e.support import launch_registry_rows, picker_env, prepare_launch_sandbox

sys.path.insert(0, str(ROOT / "src"))
from herdr_ai_memory.ai_memory_api import AiMemoryRunClient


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

    def start_session(self, cwd: Path, prompt: str = "Local hook verification.") -> str:
        """Start a native thread and trigger SessionStart before any model call."""
        result = self.call("thread/start", {
            "cwd": str(cwd), "approvalPolicy": "never", "sandbox": "read-only",
        })
        session_id = result["thread"]["id"]
        # Codex delays SessionStart until the first turn. The sandbox provider
        # points to a closed loopback port, so no external model is contacted.
        self.call("turn/start", {
            "threadId": session_id,
            "input": [{"type": "text", "text": prompt}],
        })
        return session_id

    def close(self) -> None:
        """Shut down the backend; Sandbox also owns cleanup on failure."""
        self.process.stdin.close()
        self.process.wait(timeout=10)
        self.process.stdout.close()


def install_recorded_hook(sandbox: Sandbox, executable: str, *,
                          base_url: str = "http://127.0.0.1:9",
                          repo_root: bool = False) -> Path:
    """Install real native hooks and record SessionStart output unchanged."""
    command = ["ai-memory", "install-hooks", "--agent", "codex", "--apply"]
    if repo_root:
        command.extend(["--project-strategy", "repo-root"])
    sandbox.run(command)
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
        "        'cwd': json.loads(payload).get('cwd'),\n"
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
        f'base_url = {json.dumps(base_url)}\n'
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


def memory_request(sandbox: Sandbox, path: str, body: dict | list | None = None) -> dict:
    """Use the official lifecycle API in the throwaway local server."""
    client = AiMemoryRunClient(sandbox.env, database_path=sandbox.database_path())
    token = client.environment.get("AI_MEMORY_AUTH_TOKEN")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(
        sandbox.env["AI_MEMORY_SERVER_URL"] + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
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


def wait_for_hook(sandbox: Sandbox, evidence: Path, session_id: str, *, after: int = 0) -> dict:
    """Wait for the real hook associated with one native session ID."""
    def probe():
        if not evidence.exists():
            return None
        for line in evidence.read_text(encoding="utf-8").splitlines()[after:]:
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
    executable = real_codex(sandbox)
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


def seed_project_handoff(sandbox: Sandbox) -> None:
    """Leave a legacy baton for a different task through the real hook API."""
    session_id = str(uuid.uuid4())
    events = []
    for event, body in (
        ("session-start", {}),
        ("user-prompt", {"prompt": "FOREIGN-HANDOFF-734"}),
        ("stop", {"last_assistant_message": "FOREIGN-HANDOFF-734"}),
        ("session-end", {}),
    ):
        query = urlencode({"event": event, "agent": "codex", "cwd": str(sandbox.repo),
                           "workspace": "default", "project": "codex-daemon-test"})
        events.append({"url": sandbox.env["AI_MEMORY_SERVER_URL"] + "/hook?" + query,
                       "body": {"session_id": session_id, "cwd": str(sandbox.repo), **body}})
    result = memory_request(sandbox, "/hook/batch", events)
    require(result.get("accepted") == len(events), f"handoff fixture was not captured: {result}")


def foreign_handoff_state(sandbox: Sandbox) -> str:
    """Inspect the synthetic third task's baton without claiming or changing it."""
    with sqlite3.connect(sandbox.database_path().as_uri() + "?mode=ro", uri=True) as connection:
        rows = connection.execute(
            "SELECT state FROM handoffs WHERE summary LIKE '%FOREIGN-HANDOFF-734%' "
            "OR open_questions LIKE '%FOREIGN-HANDOFF-734%'",
        ).fetchall()
    require(len(rows) == 1, f"expected one foreign handoff fixture, found {rows}")
    return rows[0][0]


def real_codex(sandbox: Sandbox) -> str:
    """Resolve host shims before changing HOME so mise cannot install into the sandbox."""
    executable = shutil.which("codex", path=sandbox.env["PATH"].split(os.pathsep, 1)[1])
    require(executable, "install Codex and use --sandbox native for this scenario")
    if Path(executable).resolve().name == "mise":
        result = subprocess.run([str(Path(executable).resolve()), "which", "codex"],
                                capture_output=True, text=True, check=True)
        executable = result.stdout.strip()
        require(Path(executable).is_file(), "mise did not resolve an installed Codex executable")
    return executable


@scenario("codex-concurrent-context")
def scenario_codex_concurrent_context(sandbox: Sandbox) -> None:
    """Refuse ambiguous startup and resume the exact native session beside another active run."""
    executable = real_codex(sandbox)
    print(sandbox.run([executable, "--version"]).stdout.strip())
    print(sandbox.run(["ai-memory", "--version"]).stdout.strip())
    sandbox.init_repo()
    (sandbox.repo / ".ai-memory.toml").write_text(
        'workspace = "default"\nproject = "codex-daemon-test"\n', encoding="utf-8",
    )
    sandbox.start_ai_memory()
    evidence = install_recorded_hook(sandbox, executable)
    seed = prepare_run(sandbox, "selected-519", new=True)
    initial = CodexAppServer(executable, sandbox, {
        "AI_MEMORY_RUN_ID": seed["run_id"],
        "AI_MEMORY_WORKSTREAM_ID": seed["workstream_id"],
    }, "codex-original-session")
    native_id = initial.start_session(sandbox.repo, prompt="SELECTED-WORKSTREAM-519")
    wait_for_hook(sandbox, evidence, native_id)
    finish_run(sandbox, seed, native_id, "SELECTED-WORKSTREAM-519")
    initial.close()

    stale = prepare_run(sandbox, "stale", new=True)
    finish_run(sandbox, stale, str(uuid.uuid4()), "STALE-DAEMON-CONTEXT")
    selected = prepare_run(sandbox, "selected-519", new=False)
    competing = prepare_run(sandbox, "competing", new=True)
    seed_project_handoff(sandbox)
    server = CodexAppServer(executable, sandbox, {
        "AI_MEMORY_RUN_ID": stale["run_id"],
        "AI_MEMORY_WORKSTREAM_ID": stale["workstream_id"],
    }, "codex-shared-concurrent-backend")
    try:
        session_id = server.start_session(sandbox.repo)
        hook = wait_for_hook(sandbox, evidence, session_id)
        require(hook["supplied_run"] == stale["run_id"], "stale daemon identity was not reproduced")
        output = json.loads(hook["stdout"])
        status = memory_request(sandbox, f'/workstream/runs/{selected["run_id"]}')
        observed = {
            "stale_run_in_hook": hook["supplied_run"] == stale["run_id"],
            "selected_context_delivered": status["context_delivered"],
            "startup_stopped": output.get("continue") is False,
            "foreign_handoff_delivered": "FOREIGN-HANDOFF-734" in hook["stdout"],
            "foreign_handoff_state": foreign_handoff_state(sandbox),
        }
        (sandbox.logs / "codex-concurrent-startup.json").write_text(
            json.dumps(observed, indent=2) + "\n", encoding="utf-8",
        )
        print(json.dumps({"scenario": "codex-concurrent-context", "startup": observed}), flush=True)
        require(not observed["foreign_handoff_delivered"],
                "managed startup received another task's handoff (AI Memory upstream #2194)")
        require(observed["foreign_handoff_state"] == "open", "ambiguous startup consumed the foreign handoff")
        require(output.get("continue") is False, "ambiguous SessionStart did not stop the turn")
        require("multiple active runs" in output.get("stopReason", ""), "refusal did not explain ambiguity")
        def blocked_turn():
            thread = server.call("thread/read", {"threadId": session_id, "includeTurns": True})["thread"]
            turns = thread.get("turns", [])
            return turns[-1] if turns and turns[-1]["status"] != "inProgress" else None

        turn = sandbox.wait_until("Codex honoring the startup refusal", blocked_turn, timeout=15)
        require(turn["status"] == "completed" and turn.get("error") is None,
                f"Codex attempted a model turn instead of stopping at SessionStart: {turn}")
        status = memory_request(sandbox, f'/workstream/runs/{selected["run_id"]}')
        require(not status["context_delivered"], "ambiguous startup consumed selected context")

        # The same persistent backend can safely resume a known native ID,
        # despite both runs remaining eligible and its process env being stale.
        after = len(evidence.read_text(encoding="utf-8").splitlines())
        server.call("thread/resume", {"threadId": native_id, "cwd": str(sandbox.repo)})
        server.call("turn/start", {"threadId": native_id,
                    "input": [{"type": "text", "text": "Local resume hook verification."}]})
        hook = wait_for_hook(sandbox, evidence, native_id, after=after)
        require(hook["supplied_run"] == stale["run_id"], "resume bypassed the stale shared backend")
        status = memory_request(sandbox, f'/workstream/runs/{selected["run_id"]}')
        require(status["context_delivered"], "resumed workstream context was not delivered")
        require(status.get("native_session_id") == native_id, "resume linked to another native session")
        context = json.loads(hook["stdout"]).get("hookSpecificOutput", {}).get("additionalContext", "")
        # Same-native resume already owns its history; an empty portable delta
        # is valid and must not be mistaken for failed context delivery.
        history = json.dumps(server.call("thread/read", {"threadId": native_id, "includeTurns": True}))
        require("SELECTED-WORKSTREAM-519" in history, "selected native history is missing")
        require("FOREIGN-HANDOFF-734" not in history, "foreign handoff contaminated native history")
        require("FOREIGN-HANDOFF-734" not in context, "foreign task's handoff leaked on resume")
        require("STALE-DAEMON-CONTEXT" not in context, "stale daemon history leaked on resume")
        other = memory_request(sandbox, f'/workstream/runs/{competing["run_id"]}')
        require(other["state"] == "active" and not other["context_delivered"], "competing run was modified")
        require(foreign_handoff_state(sandbox) == "open", "foreign handoff was consumed instead of preserved")
        print("codex-concurrent-context: ambiguous startup stopped; exact native resume delivered only selected history and preserved the other run and handoff")
    finally:
        server.close()
        for run in (selected, competing):
            memory_request(sandbox, f'/workstream/runs/{run["run_id"]}/cancel', {})


class GitContextModel(BaseHTTPRequestHandler):
    """Record the directory Codex exposes to a model over the Responses API."""

    def log_message(self, *_args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = [part.get("text", "") for item in request["input"]
                    for part in item.get("content", []) if isinstance(part, dict)]
        contexts = [match for message in messages
                    for match in re.findall(r"<environment_context>\s*<cwd>(.*?)</cwd>", message)]
        for prompt in self.server.prompts:
            if prompt in messages and contexts:
                self.server.contexts[prompt] = contexts[-1]
                if hasattr(self.server, "turns"):
                    self.server.turns[prompt] = messages
        reply = {"type": "message", "id": f"msg_{uuid.uuid4().hex}", "role": "assistant",
                 "content": [{"type": "output_text", "text": "Git context received.", "annotations": []}],
                 "status": "completed"}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in (
            {"type": "response.output_item.done", "output_index": 0, "item": reply},
            {"type": "response.completed", "response": {"id": f"resp_{uuid.uuid4().hex}", "output": [reply]}},
        ):
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())


@scenario("codex-worktree-context")
def scenario_codex_worktree_context(sandbox: Sandbox) -> None:
    """Launch and resume real Codex in Herdr and verify its model and shell context."""
    executable = real_codex(sandbox)
    fixture = prepare_launch_sandbox(sandbox)
    fake = sandbox.bin / "codex"
    fake.unlink()
    fake.symlink_to(executable)
    with ThreadingHTTPServer(("127.0.0.1", 0), GitContextModel) as model:
        model.prompts = ("Identify the active Git checkout, repository and branch.",
                         "Check the active Git context again.")
        model.contexts = {}
        worker = Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            evidence = install_recorded_hook(sandbox, executable, repo_root=True,
                                             base_url=f"http://127.0.0.1:{model.server_port}")
            config = sandbox.home / ".codex" / "config.toml"
            with config.open("a") as handle:
                pilot = sandbox.home / ".herdr" / "worktrees" / sandbox.repo.name / "pilot"
                for root in (sandbox.repo, pilot):
                    handle.write(f'\n[projects.{json.dumps(str(root))}]\ntrust_level = "trusted"\n')
            _run_codex_worktree_context(sandbox, fixture, model, evidence)
        finally:
            model.shutdown()
            worker.join()


def _run_codex_worktree_context(sandbox, fixture, model, evidence):
    picker = [sys.executable, str(ROOT / "scripts/herdr-ai-memory-picker")]
    sandbox.run(picker, cwd=sandbox.repo,
                env=picker_env(sandbox, fixture, E2E_FZF_PICK="__new__", E2E_FZF_KEYS="w,enter",
                               E2E_FZF_KEY_FILE=str(sandbox.root / "codex-worktree-keys")),
                input="pilot\n\n", timeout=30)
    record = launch_registry_rows(sandbox, fixture, "pilot")[0]
    checkout = Path(record["checkout_root"])
    pane = record["pane_id"]
    git_common = sandbox.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             cwd=sandbox.repo).stdout.strip()

    def submit(text, visible=None):
        sandbox.run(["herdr", "pane", "send-text", pane, text])
        sandbox.run(["herdr", "pane", "wait-output", pane, "--source", "visible",
                     "--match", visible or text.lstrip("!").split()[0], "--timeout", "5000"])
        sandbox.run(["herdr", "pane", "send-keys", pane, "right", "enter"])

    def run_turn(prompt):
        ready = sandbox.run(["herdr", "pane", "wait-output", pane, "--source", "visible",
                             "--match", "›", "--timeout", "15000"], check=False)
        if ready.returncode:
            screen = sandbox.run(["herdr", "pane", "read", pane, "--source", "recent-unwrapped"]).stdout
            raise E2EFailure(f"Codex did not reach its prompt: {screen}")
        submit(prompt)
        try:
            observed = sandbox.wait_until("Codex model context", lambda: model.contexts.get(prompt), timeout=12)
        except E2EFailure as error:
            screen = sandbox.run(["herdr", "pane", "read", pane, "--source", "recent-unwrapped"]).stdout
            raise E2EFailure(f"{error}\n{screen}") from error
        require(observed == str(checkout), f"Codex model context {observed!r}: expected {checkout}")
        sandbox.run(["herdr", "pane", "wait-output", pane, "--source", "visible",
                     "--match", "Git context received.", "--timeout", "5000"])

    def check_native_shell(marker):
        # Keep the expected result on one terminal line even in a narrow split.
        expected = hashlib.sha256(f"{checkout}\n{git_common}\npilot\n{marker}\n".encode()).hexdigest()[:12]
        submit("!{ git rev-parse --show-toplevel --path-format=absolute --git-common-dir; "
               "git symbolic-ref --quiet --short HEAD || git rev-parse HEAD; "
               f"printf '%s\\n' {marker}; }} | sha256sum | cut -c1-12", visible="git")
        sandbox.run(["herdr", "pane", "wait-output", pane, "--source", "recent-unwrapped",
                     "--match", expected, "--timeout", "5000"])

    run_turn(model.prompts[0])
    check_native_shell("first")
    first = json.loads(evidence.read_text().splitlines()[-1])
    require(first["cwd"] == str(checkout) and first["supplied_run"],
            f"first Codex SessionStart used the wrong checkout or lacked a managed run: {first!r}")
    first_status = memory_request(sandbox, f"/workstream/runs/{first['supplied_run']}")
    require(first_status["context_delivered"] and first_status["native_session_id"] == first["session"],
            "AI Memory did not bind the initial Codex session to its managed run")
    submit("/exit")
    sandbox.wait_until("first Codex run finished",
                       lambda: memory_request(sandbox, f"/workstream/runs/{first['supplied_run']}")["state"] != "active")
    sandbox.run(picker, cwd=sandbox.repo,
                env=picker_env(sandbox, fixture, E2E_FZF_PICK="pilot", E2E_FZF_KEYS="f,enter",
                               E2E_FZF_KEY_FILE=str(sandbox.root / "codex-resume-keys")),
                timeout=30)
    run_turn(model.prompts[1])
    check_native_shell("resumed")
    resumed = json.loads(evidence.read_text().splitlines()[-1])
    require(resumed["session"] == first["session"] and resumed["cwd"] == str(checkout),
            f"Codex resumed a different chat or checkout: {first!r} -> {resumed!r}")
    with sqlite3.connect(sandbox.database_path().as_uri() + "?mode=ro", uri=True) as database:
        runs = database.execute(
            "SELECT r.id, w.cwd, w.project_id FROM managed_runs r "
            "JOIN workstreams w ON w.id = r.workstream_id WHERE w.name = 'pilot' ORDER BY r.started_at",
        ).fetchall()
    require(len(runs) == 2 and runs[0][1:] == runs[1][1:] and runs[1][1] == str(checkout),
            f"resume did not create one new run in the same checkout and project: {runs!r}")
    run_id = str(uuid.UUID(bytes=runs[1][0]))
    resumed_status = memory_request(sandbox, f"/workstream/runs/{run_id}")
    require(resumed_status["context_delivered"] and resumed_status["native_session_id"] == first["session"],
            f"AI Memory did not bind the resumed Codex session to its new managed run: {resumed_status!r}")
    print(f"codex-worktree-context: Codex identified {checkout}, {git_common}, and pilot before and after resume")
