from pathlib import Path
import tempfile
import unittest

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.keybindings import sync_restart_fresh_binding


class RestartFreshKeybindingTests(unittest.TestCase):
    def test_enabled_binding_is_installed_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("prefix = \"ctrl+space\"\n")
            self.assertTrue(sync_restart_fresh_binding(path, True))
            self.assertFalse(sync_restart_fresh_binding(path, True))
            content = path.read_text()
            self.assertEqual(content.count('key = "prefix+f"'), 1)
            self.assertIn('type = "plugin_action"', content)

    def test_disabled_binding_removes_only_managed_block(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('prefix = "ctrl+a"\n')
            sync_restart_fresh_binding(path, True)
            sync_restart_fresh_binding(path, False)
            self.assertEqual(path.read_text(), 'prefix = "ctrl+a"\n')

    def test_manual_prefix_f_is_preserved_and_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            original = '[[keys.command]]\nkey = "prefix+f"\ntype = "shell"\ncommand = "manual"\n'
            path.write_text(original)
            with self.assertRaisesRegex(PluginError, "expected shortcut available"):
                sync_restart_fresh_binding(path, True)
            self.assertEqual(path.read_text(), original)
