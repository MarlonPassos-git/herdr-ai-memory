import tomllib
import unittest
from pathlib import Path

from herdr_ai_memory import __version__


class ManifestTests(unittest.TestCase):
    def test_manifest_declares_linux_popup_contract(self):
        root = Path(__file__).resolve().parents[1]
        manifest = tomllib.loads((root / "herdr-plugin.toml").read_text())
        self.assertEqual(manifest["id"], "marlonpassos.herdr-ai-memory")
        self.assertEqual(manifest["version"], __version__)
        self.assertEqual(manifest["min_herdr_version"], "0.8.0")
        self.assertEqual(manifest["platforms"], ["linux"])
        self.assertEqual(
            manifest["startup"], [{"command": ["scripts/herdr-ai-memory-restore"]}],
        )
        self.assertEqual(manifest["panes"][0]["placement"], "popup")
        self.assertEqual(manifest["panes"][0]["command"], ["herdr-ai-memory-picker"])
        self.assertEqual((manifest["panes"][0]["width"], manifest["panes"][0]["height"]), ("80%", "70%"))
        self.assertEqual(manifest["panes"][1]["id"], "restart-fresh-confirm")
        self.assertEqual(manifest["panes"][1]["placement"], "popup")
        self.assertEqual(manifest["panes"][1]["title"], "Restart AI Agent Fresh")
        self.assertEqual(manifest["panes"][2]["id"], "switch-agent-confirm")
        self.assertEqual(manifest["panes"][2]["placement"], "popup")
        self.assertEqual(manifest["panes"][2]["command"], ["herdr-ai-memory-switch-agent-confirm"])
        self.assertEqual(manifest["panes"][3]["id"], "command-palette")
        self.assertEqual(manifest["panes"][3]["placement"], "popup")
        self.assertEqual(manifest["panes"][3]["command"], ["herdr-ai-memory-palette"])
        self.assertEqual(manifest["actions"][0]["id"], "restart-codex-fresh")
        self.assertEqual(manifest["actions"][0]["title"], "Restart AI Agent Fresh")
        self.assertEqual(manifest["actions"][0]["contexts"], ["pane"])
        self.assertEqual(manifest["actions"][1]["id"], "switch-agent")
        self.assertEqual(manifest["actions"][1]["contexts"], ["pane"])
        self.assertEqual(manifest["actions"][1]["command"], ["herdr-ai-memory-switch-agent-action"])
        self.assertEqual(manifest["actions"][2]["id"], "command-palette")
        self.assertEqual(manifest["actions"][2]["contexts"], ["pane"])
        self.assertEqual(manifest["actions"][2]["command"], ["herdr-ai-memory-palette-action"])
        self.assertEqual(manifest["events"], [{"on": "workspace.closed", "command": ["herdr-ai-memory-workspace-closed"]}])

    def test_entrypoints_are_executable(self):
        root = Path(__file__).resolve().parents[1]
        for relative in ("bin/herdr-ai-memory", "scripts/herdr-ai-memory-picker",
                         "scripts/herdr-ai-memory-close-workspace",
                         "scripts/herdr-ai-memory-workspace-closed",
                         "scripts/herdr-ai-memory-restore",
                         "scripts/herdr-ai-memory-restart-fresh-action",
                         "scripts/herdr-ai-memory-restart-fresh-confirm",
                         "scripts/herdr-ai-memory-switch-agent-action",
                         "scripts/herdr-ai-memory-switch-agent-confirm",
                         "scripts/herdr-ai-memory-palette-action",
                         "scripts/herdr-ai-memory-palette",
                         "scripts/install-local", "scripts/run_tests.py"):
            self.assertTrue((root / relative).stat().st_mode & 0o111, relative)
