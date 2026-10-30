"""Validate project collision recovery against the native AI Memory 3.3 API."""

from dataclasses import replace
import json
from pathlib import Path
import shlex
import socket
import sqlite3
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import uuid

from e2e.registry import scenario
from e2e.sandbox import Sandbox, require
from e2e.config import PLUGIN_ID, ROOT
from e2e.support import LaunchFixture, picker_env
from herdr_ai_memory.ai_memory_api import AiMemoryRunClient
from herdr_ai_memory.commands import build_agent_command
from herdr_ai_memory.database import WorkstreamRepository
from herdr_ai_memory.commands import HerdrClient
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.lifecycle import RunTerminator
from herdr_ai_memory.models import ProjectScope
from herdr_ai_memory.processes import ProcfsInspector
from herdr_ai_memory.projects import resolve_project_scope
from herdr_ai_memory.registry import LaunchRegistry
from herdr_ai_memory.sessions import HerdrSession


@scenario("project-id-recovery")
def scenario_project_id_recovery(sandbox: Sandbox) -> None:
    """Choose and remember colliding projects, resume by ID, and finalize the exact pinned orphan (3.3+)."""
    sandbox.init_repo()
    (sandbox.repo / ".ai-memory.toml").write_text('workspace = "default"\nproject = "widget"\n')
    sandbox.start_ai_memory()
    database = sandbox.database_path()
    server = sandbox.processes[-1][0]
    server.terminate()
    server.wait(timeout=10)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    # Only historical project metadata is synthesized, offline in this disposable
    # database. All workstream/run/session mutations below use official endpoints.
    with sqlite3.connect(database) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(managed_runs)")}
        require("scope_by_id" in columns, "project-id-recovery requires AI Memory 3.3+")
        workspace = connection.execute("SELECT id FROM workspaces WHERE name='default'").fetchone()[0]
        for identifier, name in ((first, "widget"), (second, "acme-widget")):
            connection.execute(
                "INSERT INTO projects (id, workspace_id, name, created_at, canonical_name, legacy_name, "
                "identity, identity_source) VALUES (?, ?, ?, 0, ?, 'widget', '', '')",
                (uuid.UUID(identifier).bytes, workspace, name, name),
            )
    sandbox.start_ai_memory()
    api = AiMemoryRunClient(sandbox.env, database_path=database)
    repository = WorkstreamRepository(database)
    scope = ProjectScope("default", "widget", sandbox.repo)

    for identifier in (first, second):
        command = build_agent_command("new", "shared", "codex", workspace="default",
                                      project="widget", project_id=identifier)
        sandbox.run(shlex.split(command), cwd=sandbox.repo,
                    env={"E2E_HARNESS_MODE": "exit"}, timeout=60)
    selected = resolve_project_scope(scope, repository, sandbox.root, api=api,
                                     chooser=lambda choices, _: next(c for c in choices if c.project_id == second))
    require(selected.project_id == second, "wrong project selected")
    def no_choice(*unused):
        raise AssertionError("saved project should not prompt again")
    require(resolve_project_scope(scope, repository, sandbox.root, api=api, chooser=no_choice) == selected,
            "saved choice changed")
    require([row.project_id for row in repository.list_for(selected)] == [second],
            "same-name workstream crossed projects")
    resumed = build_agent_command("resume", "shared", "codex", workspace="default",
                                  project="widget", project_id=second)
    sandbox.run(shlex.split(resumed), cwd=sandbox.repo,
                env={"E2E_HARNESS_MODE": "exit"}, timeout=60)

    sandbox.run(["herdr", "plugin", "link", str(ROOT)])
    config_dir = sandbox.run(["herdr", "plugin", "config-dir", PLUGIN_ID]).stdout.strip()
    config_dir = Path(config_dir)
    (config_dir / "config.toml").write_text(f'database_path = "{database}"\n')
    sandbox.start_herdr()
    workspace_id, tab_id, pane_id = sandbox.create_workspace("widget")
    fixture = LaunchFixture(config_dir, workspace_id, tab_id, pane_id)
    sandbox.run([sys.executable, str(ROOT / "scripts/herdr-ai-memory-picker")],
                cwd=sandbox.repo, env=picker_env(
                    sandbox, fixture, E2E_FZF_PICKS=f"acme-widget  [{second}],shared",
                    E2E_FZF_KEY_FILE=str(sandbox.root / "project-picker-keys")), timeout=60)
    active = sandbox.wait_until("ID-selected live Herdr run", lambda: next(
        (r for r in repository.active_for_checkout(sandbox.repo) if r.project_id == second), None))
    session = HerdrSession(sandbox.session, str(sandbox.socket_path()))
    registry = LaunchRegistry(config_dir / "launches.json", session)
    record = registry.find(sandbox.repo, "shared", second)
    require(record is not None and record.ai_memory_project_id == second, "launch lost its selected UUID")
    herdr = HerdrClient(sandbox.env["HERDR_BIN_PATH"], session=session, environment=sandbox.env)
    terminator = RunTerminator(herdr, ProcfsInspector(), api, registry)
    sandbox.wait_until("agent process ready for certification", lambda: len(
        herdr.process_info(record.pane_id).get("foreground_processes", [])) >= 2)
    previous_run = active.active_run.run_id
    terminator.terminate(active, sandbox.repo, workspace_id, retain_launch=True)

    sandbox.run(["herdr", "server", "stop"])
    sandbox.wait_until("Herdr stopped before cold restore", lambda: "not running" in sandbox.run(
        ["herdr", "status", "server"], check=False).stdout)
    sandbox.start_herdr()
    active = sandbox.wait_until("cold-restored UUID run", lambda: next(
        (r for r in repository.active_for_checkout(sandbox.repo) if r.project_id == second), None))
    require(active.active_run.run_id != previous_run, "cold restore reused the old run")
    sandbox.wait_until("restored agent process", lambda: len(
        herdr.process_info(record.pane_id).get("foreground_processes", [])) >= 2)
    terminator.terminate(active, sandbox.repo, workspace_id)
    print("project-id-recovery: real Herdr selection, process certification and cold restore passed")

    def request(path, body=None):
        headers = {"Content-Type": "application/json"}
        token = api.environment.get("AI_MEMORY_AUTH_TOKEN")
        if token:
            headers["Authorization"] = "Bearer " + token
        call = Request(api.endpoint + path, headers=headers,
                       data=json.dumps(body).encode() if body is not None else None)
        with urlopen(call, timeout=10) as response:
            return json.load(response)

    def read(sql, values=()):
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(sql, values)]

    native_sessions = {}
    for identifier in (first, second):
        row = read("SELECT * FROM workstreams WHERE project_id=?", (uuid.UUID(identifier).bytes,))[0]
        prepared = request("/workstream/runs", {
            "workspace": "default", "project": "", "project_id": identifier,
            "cwd": str(sandbox.repo), "repo_fingerprint": row["repo_fingerprint"],
            "worktree_fingerprint": row["worktree_fingerprint"], "agent": "codex",
            "lease_owner": f"{socket.gethostname()}:99999999", "workstream": "shared",
        })
        native_sessions[identifier] = str(uuid.uuid4())
        query = urlencode({"event": "session-start", "agent": "codex",
                           "cwd": str(sandbox.repo), "managed_run": prepared["run_id"]})
        ack = request("/hook/batch", [{"url": api.endpoint + "/hook?" + query,
                                      "body": {"session_id": native_sessions[identifier],
                                               "cwd": str(sandbox.repo)}}])
        require(ack["accepted"] == 1, f"native session start refused: {ack}")

    runs = repository.active_for_checkout(sandbox.repo)
    target = next(row.active_run for row in runs if row.project_id == second)
    require(target.scope_by_id and target.native_session_id == native_sessions[second],
            "native session did not bind to the selected project")
    require(api.finalize_session(target, "default", "widget"), "pinned orphan did not finalize")
    ended = {str(uuid.UUID(bytes=row["id"])): row["ended_at"] for row in read("SELECT id,ended_at FROM sessions")}
    require(ended[native_sessions[second]] is not None, "selected native session is still open")
    require(ended[native_sessions[first]] is None, "foreign project's native session was closed")
    for run in runs:
        api.cancel(run.active_run)
    try:
        api.list_workstreams(replace(scope, project_id=str(uuid.uuid4())))
    except PluginError:
        pass
    else:
        raise AssertionError("unknown project ID was accepted")
    print("project-id-recovery: explicit choice persisted; equal names isolated; exact pinned orphan finalized")
