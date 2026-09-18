"""Run lifecycle scenarios: termination, close events and cold restore."""

import json
import os
import signal
import sys
from pathlib import Path

from e2e.config import PLUGIN_ID, ROOT
from e2e.registry import scenario
from e2e.sandbox import E2EFailure, Sandbox, require
from e2e.support import (
    _run_with_state,
    _run_without_state,
    assert_launch_outcome,
    launch_picker,
    launch_registry_rows,
    picker_env,
    prepare_launch_sandbox,
)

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
