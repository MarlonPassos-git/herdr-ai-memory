from pathlib import Path
from unittest.mock import Mock, patch
import tempfile
import unittest

from herdr_ai_memory.palette import run_command_palette


class PaletteFlowTests(unittest.TestCase):
    def environment(self, config_dir: str, checkout: str) -> dict[str, str]:
        return {
            "HERDR_PLUGIN_CONFIG_DIR": config_dir, "HERDR_BIN_PATH": "herdr-test",
            "HERDR_PLUGIN_ID": "marlonpassos.herdr-ai-memory",
            "HERDR_AI_MEMORY_SOURCE_WORKSPACE": "w1", "HERDR_AI_MEMORY_SOURCE_TAB": "t1",
            "HERDR_AI_MEMORY_SOURCE_PANE": "p1", "HERDR_AI_MEMORY_SOURCE_CWD": checkout,
        }

    def write_config(self, directory: str, extra: str = "") -> str:
        path = Path(directory) / "config.toml"
        path.write_text(f'database_path = "/memory.sqlite"\n{extra}')
        return directory

    def test_no_enabled_command_reports_without_opening(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(
                directory,
                "[restart_fresh_action]\nenabled = false\n[switch_agent_action]\nenabled = false\n",
            )
            chooser = Mock()
            reporter = Mock()
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                status = run_command_palette(self.environment(config, directory), chooser, Mock(), reporter)
            self.assertEqual(status, 0)
            chooser.assert_not_called()
            run.assert_not_called()
            self.assertIn("Nenhum comando", reporter.call_args.args[0])

    def test_choice_opens_matching_entrypoint_with_source_context(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(directory)
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                run.return_value.returncode = 0
                status = run_command_palette(
                    self.environment(config, directory),
                    lambda commands: "switch-agent-confirm",
                )
            self.assertEqual(status, 0)
            command = run.call_args.args[0]
            self.assertIn("switch-agent-confirm", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_PANE=p1", command)
            self.assertIn(f"HERDR_AI_MEMORY_SOURCE_CWD={directory}", command)

    def test_cancel_does_not_open_entrypoint(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(directory)
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                status = run_command_palette(self.environment(config, directory), lambda commands: None)
            self.assertEqual(status, 0)
            run.assert_not_called()

    def test_open_failure_keeps_popup_and_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(directory)
            reporter = Mock()
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                run.return_value.returncode = 1
                run.return_value.stderr = "popup denied"
                status = run_command_palette(
                    self.environment(config, directory),
                    lambda commands: "restart-fresh-confirm",
                    Mock(return_value=""), reporter,
                )
            self.assertEqual(status, 1)
            self.assertIn("Paleta de comandos falhou", reporter.call_args.args[0])
