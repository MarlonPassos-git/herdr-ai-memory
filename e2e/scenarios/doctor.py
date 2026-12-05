"""Sandbox toolchain smoke scenario."""

from e2e.registry import scenario
from e2e.sandbox import Sandbox, require


@scenario("doctor")
def scenario_doctor(sandbox: Sandbox) -> None:
    """Prove the sandbox carries working Herdr and AI Memory binaries."""
    herdr_version = sandbox.run(["herdr", "--version"]).stdout.strip()
    ai_memory_version = sandbox.run(["ai-memory", "--version"]).stdout.strip().splitlines()[0]
    print(f"tools: {herdr_version}; {ai_memory_version}")
    sandbox.start_ai_memory()
    sandbox.init_repo()
    sandbox.start_herdr()
    workspace_id, _tab_id, pane_id = sandbox.create_workspace("doctor")
    sandbox.run(["herdr", "pane", "run", pane_id, "printf DOCTOR-OK"])
    sandbox.run(["herdr", "pane", "wait-output", pane_id, "--match", "DOCTOR-OK", "--timeout", "10000"])
    panes = sandbox.list_panes(workspace_id)
    require(len(panes) == 1, f"expected one pane, found {len(panes)}")
    require(str(sandbox.database_path()).endswith("memory.sqlite"), "expected AI Memory SQLite path")
