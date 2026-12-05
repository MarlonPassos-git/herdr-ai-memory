"""Shared fixtures and assertions for managed-launch scenarios."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import NamedTuple

from e2e.config import PLUGIN_ID, ROOT
from e2e.sandbox import Sandbox, require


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


def active_run_row(sandbox: Sandbox, workstream_name: str = "smoke") -> dict | None:
    """Read the newest managed run for one workstream from the sandbox SQLite."""
    connection = sqlite3.connect(f"file:{sandbox.database_path()}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT r.lease_owner, r.state FROM managed_runs r "
            "JOIN workstreams w ON w.id = r.workstream_id "
            "WHERE w.name = ? ORDER BY r.started_at DESC LIMIT 1", (workstream_name,),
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


def launch_registry_rows(sandbox: Sandbox, fixture: LaunchFixture,
                          workstream_name: str | None = "smoke") -> list[dict]:
    """Return sandbox launch records for a name, or all names when None."""
    path = fixture.config_dir / "launches.json"
    if not path.exists():
        return []
    return [
        row for row in json.loads(path.read_text(encoding="utf-8"))
        if workstream_name is None or row["workstream_name"] == workstream_name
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


def wrapper_argv(sandbox: Sandbox, workstream_name: str = "smoke") -> tuple[str, ...] | None:
    """Return the active managed-run wrapper argv from /proc, or None."""
    row = active_run_row(sandbox, workstream_name)
    if row is None:
        return None
    pid = int(row["lease_owner"].rpartition(":")[2])
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return tuple(part.decode(errors="replace") for part in raw.split(b"\0") if part)


def wait_wrapper_argv(sandbox: Sandbox, *expected: str, timeout: float = 60,
                       workstream_name: str = "smoke") -> tuple[str, ...]:
    """Wait until the active wrapper argv contains every expected argument."""
    def probe():
        argv = wrapper_argv(sandbox, workstream_name)
        if argv is not None and all(value in argv for value in expected):
            return argv
        return None

    return sandbox.wait_until(f"wrapper argv {expected!r}", probe, timeout=timeout)
