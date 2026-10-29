"""Pane action scenarios: switch agent, restart fresh, palette, disabled."""

import json
import sys

from e2e.config import PLUGIN_ID, ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox, require
from e2e.support import (
    _run_with_state,
    _run_without_state,
    LaunchFixture,
    active_run_row,
    assert_launch_outcome,
    launch_picker,
    launch_registry_rows,
    picker_env,
    prepare_launch_sandbox,
    wait_plugin_log,
    wait_wrapper_argv,
)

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

    result = sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-switch-agent-confirm")],
        cwd=sandbox.repo,
        env=picker_env(sandbox, fixture, E2E_FZF_PICK="claude", E2E_FZF_KEYS="enter"),
        input="y\n", timeout=180,
    )
    require("Run terminated." in result.stdout, "expected confirmed run termination")
    require("Wrapper persisted" not in result.stdout,
            f"expected graceful exit without a post-run menu: {result.stdout}")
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

    result = sandbox.run(
        [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-restart-fresh-confirm")],
        cwd=sandbox.repo,
        env=picker_env(sandbox, fixture),
        input="y\n", timeout=180,
    )
    require("Run terminated." in result.stdout, "expected confirmed run termination")
    require("Wrapper persisted" not in result.stdout,
            f"expected graceful exit without a post-run menu: {result.stdout}")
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


@scenario("switch-workstream")
def scenario_switch_workstream(sandbox: Sandbox) -> None:
    """Switch to existing and new workstreams through the palette without replacing panes."""
    fixture = prepare_launch_sandbox(sandbox)
    sandbox.run(
        ["ai-memory", "run", "--new", "next", "--executable", str(sandbox.bin / "codex"), "codex"],
        cwd=sandbox.repo, env={"E2E_HARNESS_MODE": "exit"}, timeout=120,
    )
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "switch-workstream")
    sandbox.wait_until("active source run", lambda: _run_with_state(sandbox, "active"), timeout=60)
    before = launch_registry_rows(sandbox, fixture)[0]
    pane_ids = {row["pane_id"] for row in sandbox.list_panes(fixture.workspace_id)}
    editor = sandbox.run_json([
        "herdr", "pane", "process-info", "--pane", before["editor_pane_id"],
    ])["result"]["process_info"]["foreground_process_group_id"]

    for target, pick, answer in (("next", "next", "y\n"), ("new-task", "__new__", "new-task\ny\n")):
        result = sandbox.run(
            [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-palette")],
            cwd=sandbox.repo,
            env=picker_env(sandbox, fixture, E2E_FZF_PICKS=f"switch-workstream,{pick}",
                           E2E_FZF_KEYS="enter,enter",
                           E2E_FZF_KEY_FILE=str(sandbox.root / f"switch-{target}-keys")),
            input=answer, timeout=180,
        )
        require("Run terminated." in result.stdout, f"source was not finalized: {result.stdout}")
        flag = "--workstream" if target == "next" else "--new"
        argv = wait_wrapper_argv(sandbox, flag, target, "codex", timeout=60, workstream_name=target)
        require("--fresh" not in argv, f"expected destination session continuity: {argv!r}")
        records = launch_registry_rows(sandbox, fixture, workstream_name=None)
        expected = {**before, "workstream_name": target}
        require(records == [expected], f"expected exactly one replacement in the same pane: {records!r}")
        require({row["pane_id"] for row in sandbox.list_panes(fixture.workspace_id)} == pane_ids,
                "workstream switching changed the layout")
        current_editor = sandbox.run_json([
            "herdr", "pane", "process-info", "--pane", before["editor_pane_id"],
        ])["result"]["process_info"]["foreground_process_group_id"]
        require(current_editor == editor, "workstream switching replaced the editor process")

    require(_run_without_state(sandbox, "active"), "original source lease stayed active")
    print("switch-workstream: existing and new destinations reused the same agent pane, editor, and layout")


@scenario("actions-disabled")
def scenario_actions_disabled(sandbox: Sandbox) -> None:
    """Disabled pane actions fail closed while workstream switching stays available."""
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
        env=picker_env(sandbox, fixture, E2E_FZF_PICK="switch-workstream"),
        input="\n",
        timeout=60, check=False,
    )
    require(result.returncode == 1, f"palette exit {result.returncode}: expected no managed source")
    require("expected recorded or unique active managed launch" in result.stdout,
            f"expected workstream switch to require a managed source, got {result.stdout!r}")
    print("actions-disabled: disabled actions failed closed; Switch workstream required a managed source")
