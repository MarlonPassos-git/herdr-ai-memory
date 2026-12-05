"""Picker option scenarios: harness choice, Fresh toggle and new workstream."""

import json
import sys

from e2e.config import ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox, require
from e2e.support import (
    launch_registry_rows,
    picker_env,
    prepare_launch_sandbox,
    wait_wrapper_argv,
)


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
