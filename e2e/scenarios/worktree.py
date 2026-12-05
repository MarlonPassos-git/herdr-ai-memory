"""Real Git worktree launch scenario."""

import json
import os
import sqlite3
import sys
from pathlib import Path

from e2e.config import ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox, require
from e2e.support import LaunchFixture, picker_env, prepare_launch_sandbox
from e2e.terminal import TerminalClient


@scenario("worktree")
def scenario_worktree(sandbox: Sandbox) -> None:
    """Create a real Git worktree and launch a new workstream on it."""
    config = sandbox.home / ".config" / "herdr" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("onboarding = false\n", encoding="utf-8")
    fixture = prepare_launch_sandbox(sandbox)
    external = sandbox.root / "external café"
    sandbox.run(["git", "worktree", "add", "--detach", str(external)], cwd=sandbox.repo)
    external_fixture = _open_external(sandbox, fixture, external)
    _verify_repeat_open(sandbox, fixture, external_fixture, external)

    sandbox.run(
        [sys.executable, str(ROOT / "scripts/herdr-ai-memory-picker")], cwd=external,
        env=picker_env(sandbox, external_fixture, HERDR_AI_MEMORY_SOURCE_CWD=str(external),
                       E2E_FZF_PICK="__new__"), input="external\n", timeout=30,
    )
    duplicate = _open_duplicate_main(sandbox, fixture, external_fixture.workspace_id)
    sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")],
        cwd=sandbox.repo,
        env=picker_env(
            sandbox, duplicate, E2E_FZF_PICK="__new__", E2E_FZF_KEYS="w,enter",
            E2E_FZF_KEY_FILE=str(sandbox.root / "fzf-keys"),
        ),
        input="feature\n\n",
        timeout=180,
    )

    def four_workspaces():
        rows = sandbox.run_json(["herdr", "workspace", "list"])["result"]["workspaces"]
        return rows if len(rows) == 4 else None

    workspaces = sandbox.wait_until("worktree workspace creation", four_workspaces, timeout=60)
    parents = [row["workspace_id"] for row in workspaces if row.get("worktree")
               and not row["worktree"]["is_linked_worktree"]]
    require(parents == [fixture.workspace_id], f"expected to keep the original worktree parent: {parents!r}")
    created = next(row for row in workspaces
                   if row["workspace_id"] not in {fixture.workspace_id, external_fixture.workspace_id,
                                                  duplicate.workspace_id})
    sandbox.run(
        [sys.executable, str(ROOT / "scripts/herdr-ai-memory-picker")], cwd=external,
        env=picker_env(sandbox, external_fixture, HERDR_AI_MEMORY_SOURCE_CWD=str(external),
                       E2E_FZF_PICK="__worktree_1"), timeout=30,
    )
    reopened = sandbox.run_json(["herdr", "workspace", "list"])["result"]["workspaces"]
    require(len(reopened) == 4 and any(row["workspace_id"] == created["workspace_id"]
                                      and row["focused"] for row in reopened),
            "opening from a linked checkout must focus the existing sibling workspace")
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

    registry_path = fixture.config_dir / "launches.json"
    source_record = next(row for row in json.loads(registry_path.read_text())
                         if row["workstream_name"] == "external")
    source_run = _active_checkout_run(sandbox, source_record, "codex")
    feature_run = _active_checkout_run(sandbox, record, "codex")
    require(source_run[1] != feature_run[1] and source_run[2] == feature_run[2],
            f"workstreams must be distinct under one memory project: {source_run!r}, {feature_run!r}")
    _switch_and_restore(sandbox, fixture, record, source_record, source_run, feature_run)
    print(f"worktree: opened {external}, created {worktree_path}, and verified isolated managed runs")


def _open_duplicate_main(sandbox, fixture, linked_id):
    sandbox.run(["herdr", "workspace", "focus", fixture.workspace_id])
    terminal = TerminalClient(["herdr", "--session", sandbox.session], sandbox.repo, sandbox.env,
                              sandbox.logs / "worktree-duplicate-terminal.log")
    try:
        sandbox.wait_until("Herdr workspace sidebar", lambda: terminal.contains("smoke"))
        os.write(terminal.master, b"\x02N")  # prefix+Shift+n, Herdr's New Workspace action

        def duplicate_workspace():
            terminal.drain()
            rows = sandbox.run_json(["herdr", "workspace", "list"])["result"]["workspaces"]
            return next((row["workspace_id"] for row in rows
                         if row["workspace_id"] not in {fixture.workspace_id, linked_id}), None)

        workspace = sandbox.wait_until("second main workspace", duplicate_workspace, timeout=10)
        pane, = sandbox.list_panes(workspace)
        require(Path(pane["cwd"]) == sandbox.repo, f"expected the second shell in main: {pane!r}")
        return LaunchFixture(fixture.config_dir, workspace, pane["tab_id"], pane["pane_id"])
    finally:
        terminal.close()


def _open_external(sandbox, fixture, checkout):
    sandbox.run([sys.executable, str(ROOT / "scripts/herdr-ai-memory-picker")],
                cwd=sandbox.repo, env=picker_env(sandbox, fixture, E2E_FZF_PICK="__worktree_0"),
                timeout=30)
    workspaces = sandbox.run_json(["herdr", "workspace", "list"])["result"]["workspaces"]
    targets = [row for row in workspaces if row["workspace_id"] != fixture.workspace_id]
    require(len(targets) == 1, f"expected one external workspace: {workspaces!r}")
    workspace_id = targets[0]["workspace_id"]
    panes = sandbox.list_panes(workspace_id)
    require(len(panes) == 1 and Path(panes[0]["cwd"]) == checkout,
            f"expected only the external workspace shell: {panes!r}")
    return LaunchFixture(fixture.config_dir, workspace_id, panes[0]["tab_id"], panes[0]["pane_id"])


def _processes(sandbox, pane_id):
    response = sandbox.run_json(["herdr", "pane", "process-info", "--pane", pane_id])
    return response["result"]["process_info"]["foreground_processes"]


def _verify_repeat_open(sandbox, fixture, external_fixture, checkout):
    registry_path = fixture.config_dir / "launches.json"
    require(not registry_path.exists(), "opening an external worktree recorded a managed launch")
    sandbox.run(["herdr", "pane", "run", external_fixture.pane_id, "codex"])

    def native_process():
        return next((row for row in _processes(sandbox, external_fixture.pane_id)
                     if row.get("cwd") == str(checkout) and
                     any(Path(arg).name == "codex" for arg in row.get("argv", []))), None)

    native = sandbox.wait_until("native harness running in the external worktree", native_process)
    reopened = _open_external(sandbox, fixture, checkout)
    require(reopened == external_fixture, "reopening replaced the external workspace")
    require(native_process()["pid"] == native["pid"], "reopening replaced the native harness")
    require(not registry_path.exists(), "reopening registered a managed launch")
    sandbox.run(["herdr", "pane", "send-keys", external_fixture.pane_id, "ctrl+c"])
    sandbox.wait_until("native harness exited", lambda: all(
        row["pid"] != native["pid"] for row in _processes(sandbox, external_fixture.pane_id)
    ))


def _active_checkout_run(sandbox, record, agent, *, after=None):
    agent_kind = "claude-code" if agent == "claude" else agent

    def probe():
        with sqlite3.connect(f"file:{sandbox.database_path()}?mode=ro", uri=True) as database:
            rows = database.execute(
                "SELECT r.id, w.id, w.project_id, w.cwd FROM managed_runs r "
                "JOIN workstreams w ON w.id = r.workstream_id "
                "WHERE w.name = ? AND r.state = 'active' AND r.agent_kind = ?",
                (record["workstream_name"], agent_kind),
            ).fetchall()
        if len(rows) != 1 or rows[0][0] == after:
            return None
        require(rows[0][3] == record["checkout_root"], f"managed scope has the wrong checkout: {rows!r}")
        processes = _processes(sandbox, record["pane_id"])
        if not any(row.get("cwd") == record["checkout_root"] and
                   any(Path(arg).name == agent for arg in row.get("argv", []))
                   for row in processes if row.get("argv")):
            return None
        return rows[0]

    return sandbox.wait_until(f"{record['workstream_name']} checkout and {agent} process", probe, timeout=20)


def _switch_and_restore(sandbox, fixture, record, source_record, source_run, feature_run):
    target = LaunchFixture(fixture.config_dir, record["workspace_id"],
                           next(row["tab_id"] for row in sandbox.list_panes(record["workspace_id"])
                                if row["pane_id"] == record["pane_id"]), record["pane_id"])
    checkout = Path(record["checkout_root"])
    sandbox.run(
        [sys.executable, str(ROOT / "scripts/herdr-ai-memory-switch-agent-confirm")], cwd=checkout,
        env=picker_env(sandbox, target, HERDR_AI_MEMORY_SOURCE_CWD=str(checkout),
                       E2E_FZF_PICK="claude"), input="y\n", timeout=30,
    )
    switched = _active_checkout_run(sandbox, record, "claude")
    require(switched[0] != feature_run[0] and switched[1:] == feature_run[1:],
            "agent switch changed the workstream's checkout or project")
    require(_active_checkout_run(sandbox, source_record, "codex") == source_run,
            "agent switch changed the other checkout's run")

    sandbox.run(["herdr", "server", "stop"])
    sandbox.wait_until("Herdr stopped", lambda: "not running" in sandbox.run(
        ["herdr", "status", "server"], check=False).stdout)
    sandbox.start_herdr()
    restored_source = _active_checkout_run(sandbox, source_record, "codex", after=source_run[0])
    restored_feature = _active_checkout_run(sandbox, record, "claude", after=switched[0])
    for prior, restored in ((source_run, restored_source), (switched, restored_feature)):
        require(prior[0] != restored[0] and prior[1:] == restored[1:],
                f"restore changed the managed checkout, workstream or project: {prior!r}, {restored!r}")
