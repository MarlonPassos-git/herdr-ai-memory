"""Managed launch scenarios: picker direct and launcher popup."""

import sys

from e2e.config import ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox
from e2e.support import (
    assert_launch_outcome,
    launch_picker,
    picker_env,
    prepare_launch_sandbox,
)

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
