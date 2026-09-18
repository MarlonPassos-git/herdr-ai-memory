from pathlib import Path
import tempfile
import unittest

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.keybindings import sync_managed_bindings


ALL_ENABLED = {
    "restart-fresh-action": True,
    "switch-agent-action": True,
    "command-palette-action": True,
}


class ManagedKeybindingTests(unittest.TestCase):
    def test_enabled_bindings_are_installed_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("prefix = \"ctrl+space\"\n")
            self.assertTrue(sync_managed_bindings(path, ALL_ENABLED))
            self.assertFalse(sync_managed_bindings(path, ALL_ENABLED))
            content = path.read_text()
            for key in ("prefix+f", "prefix+a", "prefix+m"):
                self.assertEqual(content.count(f'key = "{key}"'), 1)
            self.assertIn('type = "plugin_action"', content)
            self.assertIn("marlonpassos.herdr-ai-memory.switch-agent", content)
            self.assertIn("marlonpassos.herdr-ai-memory.command-palette", content)

    def test_disabled_bindings_remove_only_managed_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('prefix = "ctrl+a"\n')
            sync_managed_bindings(path, ALL_ENABLED)
            sync_managed_bindings(path, {})
            self.assertEqual(path.read_text(), 'prefix = "ctrl+a"\n')

    def test_only_requested_bindings_are_installed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('prefix = "ctrl+space"\n')
            sync_managed_bindings(path, {"switch-agent-action": True})
            content = path.read_text()
            self.assertIn('key = "prefix+a"', content)
            self.assertNotIn('key = "prefix+f"', content)
            self.assertNotIn('key = "prefix+m"', content)

    def test_manual_shortcut_for_any_binding_is_preserved_and_reported(self):
        for key, binding_id in (("prefix+f", "restart-fresh-action"),
                                ("prefix+a", "switch-agent-action"),
                                ("prefix+m", "command-palette-action")):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.toml"
                original = f'[[keys.command]]\nkey = "{key}"\ntype = "shell"\ncommand = "manual"\n'
                path.write_text(original)
                with self.assertRaisesRegex(PluginError, "expected shortcut available"):
                    sync_managed_bindings(path, {binding_id: True})
                self.assertEqual(path.read_text(), original)

    def test_unknown_binding_id_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            with self.assertRaisesRegex(PluginError, "expected known binding ids"):
                sync_managed_bindings(path, {"unknown": True})
