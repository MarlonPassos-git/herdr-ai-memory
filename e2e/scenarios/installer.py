"""Local installer wiring scenario."""

import sys
from pathlib import Path

from e2e.config import PLUGIN_ID, ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox, require


@scenario("install-local")
def scenario_install_local(sandbox: Sandbox) -> None:
    """Install and uninstall the local plugin wiring in an isolated HOME."""
    installer = ROOT / "scripts" / "install-local"
    result = sandbox.run([sys.executable, str(installer)], timeout=120)
    require(result.returncode == 0, f"install-local exit {result.returncode}: {result.stderr.strip()}")

    herdr_config = Path(sandbox.env["XDG_CONFIG_HOME"]) / "herdr" / "config.toml"
    content = herdr_config.read_text(encoding="utf-8")
    for marker in (
        "herdr-ai-memory: restart-fresh-action", "herdr-ai-memory: switch-agent-action",
        "herdr-ai-memory: command-palette-action", "prefix+f", "prefix+a", "prefix+m",
    ):
        require(marker in content, f"expected {marker!r} in {content!r}")

    entrypoints = Path(sandbox.env["HOME"]) / ".local" / "bin"
    for source in (
        ROOT / "bin" / "herdr-ai-memory",
        ROOT / "scripts" / "herdr-ai-memory-picker",
        ROOT / "scripts" / "herdr-ai-memory-restore",
    ):
        link = entrypoints / source.name
        require(link.is_symlink() and link.resolve() == source, f"expected {link} -> {source}")

    plugin_config = (Path(sandbox.env["XDG_CONFIG_HOME"]) / "herdr" / "plugins"
                     / "config" / PLUGIN_ID / "config.toml")
    require(plugin_config.is_file(), f"expected seeded plugin config at {plugin_config}")

    sandbox.start_herdr()
    listed = sandbox.run(["herdr", "plugin", "list"], check=False, timeout=30).stdout
    require(PLUGIN_ID in listed, f"expected linked {PLUGIN_ID} in {listed!r}")

    sandbox.run([sys.executable, str(installer), "uninstall"], timeout=120)
    require(not (entrypoints / "herdr-ai-memory").exists(), "expected entrypoints removed")
    require("prefix+f" not in herdr_config.read_text(encoding="utf-8"), "expected bindings removed")
    listed = sandbox.run(["herdr", "plugin", "list"], check=False, timeout=30).stdout
    require(PLUGIN_ID not in listed, f"expected {PLUGIN_ID} unlinked in {listed!r}")
    print("install-local: install and uninstall wiring verified")
