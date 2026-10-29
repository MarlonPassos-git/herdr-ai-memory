"""Pane action scenarios: switch agent, restart fresh, palette, disabled."""

import sys

from e2e.config import PLUGIN_ID, ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox, require
from e2e.support import (
    _run_with_state,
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
    require("No pane command" in result.stdout, f"expected empty palette, got {result.stdout!r}")
    print("actions-disabled: actions failed closed and the palette listed no commands")
