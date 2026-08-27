from pathlib import Path
import subprocess
import tempfile
import unittest

from herdr_ai_memory.config import DEFAULT_DATABASE_PATH, ensure_config, load_config, plugin_config_dir
from herdr_ai_memory.errors import PluginError


class ConfigTests(unittest.TestCase):
    def test_default_is_created_only_when_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested/config.toml"
            ensure_config(path)
            self.assertIn(str(DEFAULT_DATABASE_PATH), path.read_text())
            path.write_text('database_path = "/custom.sqlite"\n')
            ensure_config(path)
            self.assertEqual(load_config(path).database_path, Path("/custom.sqlite"))

    def test_invalid_database_path_reports_expected_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("database_path = 42\n")
            with self.assertRaisesRegex(PluginError, "expected non-empty string"):
                load_config(path)


class PluginConfigDirectoryTests(unittest.TestCase):
    def test_config_directory_uses_official_herdr_command(self):
        calls = []

        def runner(command, **options):
            calls.append((command, options))
            return subprocess.CompletedProcess(command, 0, "/tmp/plugin\n", "")

        self.assertEqual(plugin_config_dir("herdr-test", runner), Path("/tmp/plugin"))
        self.assertEqual(calls[0][0], ["herdr-test", "plugin", "config-dir",
                                      "marlonpassos.herdr-ai-memory"])

    def test_config_directory_surfaces_herdr_failure(self):
        def runner(command, **options):
            return subprocess.CompletedProcess(command, 1, "", "unknown plugin")

        with self.assertRaisesRegex(PluginError, "unknown plugin"):
            plugin_config_dir("herdr-test", runner)
