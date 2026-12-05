import subprocess
import tempfile
import unittest
from pathlib import Path

from herdr_ai_memory.config import (
    DEFAULT_DATABASE_PATH,
    ensure_config,
    ensure_restart_fresh_option,
    ensure_switch_agent_option,
    load_config,
    plugin_config_dir,
)
from herdr_ai_memory.errors import PluginError


class ConfigTests(unittest.TestCase):
    def test_default_is_created_only_when_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested/config.toml"
            ensure_config(path)
            self.assertIn(str(DEFAULT_DATABASE_PATH), path.read_text())
            config = load_config(path)
            self.assertTrue(config.restart_fresh_action_enabled)
            self.assertEqual((config.default_agent, config.configured_agents,
                              config.auto_detect_agents), ("codex", (), True))
            path.write_text('database_path = "/custom.sqlite"\n')
            ensure_config(path)
            self.assertEqual(load_config(path).database_path, Path("/custom.sqlite"))

    def test_agent_selector_normalizes_configured_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(
                'database_path = "/memory.sqlite"\n[agent_selector]\n'
                'default = "claude-code"\nagents = ["claude-code", "codex"]\nauto_detect = false\n',
            )
            config = load_config(path)
            self.assertEqual(config.default_agent, "claude")
            self.assertEqual(config.configured_agents, ("claude", "codex"))
            self.assertFalse(config.auto_detect_agents)

    def test_agent_selector_rejects_invalid_shapes(self):
        invalid_tables = [
            'default = "claude"\nagents = ["codex"]',
            'default = "codex"\nagents = ["codex", "codex"]',
            'default = "codex"\nauto_detect = "yes"',
        ]
        for table in invalid_tables:
            with self.subTest(table=table), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.toml"
                path.write_text(f'database_path = "/memory.sqlite"\n[agent_selector]\n{table}\n')
                with self.assertRaisesRegex(PluginError, "expected"):
                    load_config(path)

    def test_restart_fresh_action_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('database_path = "/memory.sqlite"\n[restart_fresh_action]\nenabled = false\n')
            self.assertFalse(load_config(path).restart_fresh_action_enabled)

    def test_missing_restart_fresh_option_is_appended_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('database_path = "/memory.sqlite"\n')
            ensure_restart_fresh_option(path)
            ensure_restart_fresh_option(path)
            self.assertEqual(path.read_text().count("[restart_fresh_action]"), 1)
            self.assertTrue(load_config(path).restart_fresh_action_enabled)

    def test_restart_fresh_action_rejects_non_boolean(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('database_path = "/memory.sqlite"\n[restart_fresh_action]\nenabled = "yes"\n')
            with self.assertRaisesRegex(PluginError, "expected boolean"):
                load_config(path)

    def test_invalid_database_path_reports_expected_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("database_path = 42\n")
            with self.assertRaisesRegex(PluginError, "expected non-empty string"):
                load_config(path)

    def test_default_creates_enabled_switch_agent_option(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested/config.toml"
            ensure_config(path)
            self.assertIn("[switch_agent_action]", path.read_text())
            self.assertTrue(load_config(path).switch_agent_action_enabled)

    def test_switch_agent_action_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('database_path = "/memory.sqlite"\n[switch_agent_action]\nenabled = false\n')
            self.assertFalse(load_config(path).switch_agent_action_enabled)

    def test_missing_switch_agent_option_is_appended_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('database_path = "/memory.sqlite"\n')
            ensure_switch_agent_option(path)
            ensure_switch_agent_option(path)
            self.assertEqual(path.read_text().count("[switch_agent_action]"), 1)
            self.assertTrue(load_config(path).switch_agent_action_enabled)

    def test_switch_agent_action_rejects_non_boolean(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('database_path = "/memory.sqlite"\n[switch_agent_action]\nenabled = "yes"\n')
            with self.assertRaisesRegex(PluginError, "expected boolean"):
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

    def test_config_directory_rejects_empty_or_relative_paths(self):
        for output in ("", "relative/plugin"):
            with self.subTest(output=output):
                def runner(command, **options):
                    return subprocess.CompletedProcess(command, 0, output, "")

                with self.assertRaisesRegex(PluginError, "expected absolute directory path"):
                    plugin_config_dir("herdr-test", runner)

    def test_config_directory_timeout_has_an_actionable_error(self):
        def runner(command, **options):
            raise subprocess.TimeoutExpired(command, options["timeout"])

        with self.assertRaisesRegex(PluginError, "config directory discovery failed.*timed out"):
            plugin_config_dir("herdr-test", runner)
