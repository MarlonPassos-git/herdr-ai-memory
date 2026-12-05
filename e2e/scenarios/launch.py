"""Managed launch scenarios: picker direct and launcher popup."""

import sys

from e2e.config import ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox, require
from e2e.support import (
    assert_launch_outcome,
    launch_picker,
    prepare_launch_sandbox,
)

sys.path.insert(0, str(ROOT / "src"))
from herdr_ai_memory.commands import build_agent_command


@scenario("managed-server-required")
def scenario_managed_server_required(sandbox: Sandbox) -> None:
    """Refuse to start a harness when its managed server is unreachable."""
    sandbox.init_repo()
    sandbox.run(["ai-memory", "init"])
    command = build_agent_command("new", "offline", "codex",
                                  workspace="default", project="repo")
    result = sandbox.run(["sh", "-c", command], cwd=sandbox.repo, check=False)
    require(result.returncode != 0, "managed launch succeeded without a reachable server")
    require("the agent was not started" in result.stderr, "expected managed launch refusal from AI Memory")
    require(not (sandbox.logs / "harness.log").exists(), "managed launch started a harness without a lease")


@scenario("launch-smoke")
def scenario_launch_smoke(sandbox: Sandbox) -> None:
    """Launch one existing workstream through the real picker, layout, and AI Memory."""
    fixture = prepare_launch_sandbox(sandbox)
    launch_picker(sandbox, fixture)
    assert_launch_outcome(sandbox, fixture, "launch-smoke")


@scenario("popup-smoke")
def scenario_popup_smoke(sandbox: Sandbox) -> None:
    """Open the real picker popup through the launcher entrypoint."""
    fixture = prepare_launch_sandbox(sandbox)
    launcher = ROOT / "bin" / "herdr-ai-memory"
    sandbox.run(
        [sys.executable, str(launcher), "--agent", "codex"],
        cwd=sandbox.repo,
        env={
            "HERDR_ENV": "1",
            "HERDR_PANE_ID": fixture.pane_id,
            "HERDR_TAB_ID": fixture.tab_id,
            "HERDR_WORKSPACE_ID": fixture.workspace_id,
            "HERDR_PLUGIN_CONFIG_DIR": str(fixture.config_dir),
            "E2E_FZF_PICK": "smoke",
        },
        timeout=120,
    )
    assert_launch_outcome(sandbox, fixture, "popup-smoke")
