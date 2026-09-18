"""Real Git worktree launch scenario."""

import json
import sys
from pathlib import Path

from e2e.config import ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox, require
from e2e.support import picker_env, prepare_launch_sandbox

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
