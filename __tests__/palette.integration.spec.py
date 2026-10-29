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

    def test_workstream_switch_remains_available_when_other_actions_are_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(
                directory,
                "[restart_fresh_action]\nenabled = false\n[switch_agent_action]\nenabled = false\n",
            )
            chooser = Mock(return_value="switch-workstream")
            environment = self.environment(config, directory)
            with patch("herdr_ai_memory.palette.confirm_switch_workstream", return_value=0) as switch:
                status = run_command_palette(environment, chooser)
            self.assertEqual(status, 0)
            chooser.assert_called_once_with((("switch-workstream", "Switch workstream"),))
            switch.assert_called_once()
            self.assertEqual(switch.call_args.args[0], environment)

    def test_switch_choice_runs_handler_in_process(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(directory)
            environment = self.environment(config, directory)
            reporter = Mock()
            with patch("herdr_ai_memory.palette.confirm_switch_agent", return_value=0) as switch:
                status = run_command_palette(
                    environment, lambda commands: "switch-agent-confirm", Mock(), reporter,
                )
            self.assertEqual(status, 0)
            switch.assert_called_once()
            self.assertEqual(switch.call_args.args[0], environment)

    def test_fresh_choice_runs_restart_handler_in_process(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(directory)
            environment = self.environment(config, directory)
            with patch("herdr_ai_memory.palette.confirm_restart_fresh", return_value=0) as restart:
                status = run_command_palette(
                    environment, lambda commands: "restart-fresh-confirm",
                )
            self.assertEqual(status, 0)
            restart.assert_called_once()
            self.assertEqual(restart.call_args.args[0], environment)

    def test_cancel_does_not_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(directory)
            with patch("herdr_ai_memory.palette.confirm_switch_agent") as switch, \
                 patch("herdr_ai_memory.palette.confirm_restart_fresh") as restart, \
                 patch("herdr_ai_memory.palette.confirm_switch_workstream") as workstream:
                status = run_command_palette(self.environment(config, directory), lambda commands: None)
            self.assertEqual(status, 0)
            switch.assert_not_called()
            restart.assert_not_called()
            workstream.assert_not_called()

    def test_handler_status_is_propagated(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(directory)
            with patch("herdr_ai_memory.palette.confirm_switch_agent", return_value=1):
                status = run_command_palette(
                    self.environment(config, directory), lambda commands: "switch-agent-confirm",
                )
            self.assertEqual(status, 1)

    def test_unknown_command_reports_and_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.write_config(directory)
            reporter = Mock()
            status = run_command_palette(
                self.environment(config, directory), lambda commands: "unknown", Mock(), reporter, Mock(),
            )
            self.assertEqual(status, 1)
            self.assertIn("Command palette failed", reporter.call_args.args[0])
