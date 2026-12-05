import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import PluginConfig
from herdr_ai_memory.palette import (
    choose_palette_command,
    enabled_commands,
    open_command_palette,
    palette_fzf_arguments,
)


class QueueExecutor:
    def __init__(self, outputs):
        """Seed deterministic fzf responses."""

        self.outputs = iter(outputs)
        self.calls = []

    def __call__(self, *args, **kwargs):
        """Return next simulated subprocess response."""

        self.calls.append((args, kwargs))
        response = next(self.outputs)
        returncode, output = response if isinstance(response, tuple) else (0, response)
        return subprocess.CompletedProcess(args[0], returncode, output, "")


class PaletteChoiceTests(unittest.TestCase):
    def test_enabled_commands_respect_feature_flags(self):
        both = PluginConfig(Path("/memory.sqlite"))
        self.assertEqual([item[0] for item in enabled_commands(both)],
                         ["restart-fresh-confirm", "switch-agent-confirm", "switch-workstream"])
        only_switch = PluginConfig(Path("/memory.sqlite"), restart_fresh_action_enabled=False)
        self.assertEqual(enabled_commands(only_switch), (("switch-agent-confirm", "Switch agent"),
                                                        ("switch-workstream", "Switch workstream")))
        none = PluginConfig(Path("/memory.sqlite"), restart_fresh_action_enabled=False,
                            switch_agent_action_enabled=False)
        self.assertEqual(enabled_commands(none), (("switch-workstream", "Switch workstream"),))

    def test_choose_returns_selected_entrypoint(self):
        commands = (("restart-fresh-confirm", "Restart"), ("switch-agent-confirm", "Switch agent"))
        selected = choose_palette_command(
            commands, QueueExecutor(["switch-agent-confirm\tSwitch agent\n"]),
        )
        self.assertEqual(selected, "switch-agent-confirm")

    def test_choose_cancel_returns_none(self):
        commands = (("switch-agent-confirm", "Switch agent"),)
        self.assertIsNone(choose_palette_command(commands, QueueExecutor([(130, "")])))

    def test_choose_rejects_unknown_selection(self):
        commands = (("switch-agent-confirm", "Switch agent"),)
        executor = QueueExecutor(["unknown\tNope\n"])
        with self.assertRaisesRegex(PluginError, "expected one of"):
            choose_palette_command(commands, executor)

    def test_fzf_contract_has_prompt_and_cancel(self):
        arguments = " ".join(palette_fzf_arguments())
        self.assertIn("--prompt=Commands> ", arguments)
        self.assertIn("q:abort", arguments)
        self.assertIn("start:pos(1)", arguments)


class PaletteActionTests(unittest.TestCase):
    def action_environment(self, config_dir: str) -> dict[str, str]:
        return {
            "HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock",
            "HERDR_WORKSPACE_ID": "w1", "HERDR_TAB_ID": "t1", "HERDR_PANE_ID": "p1",
            "HERDR_PLUGIN_ID": "marlonpassos.herdr-ai-memory",
            "HERDR_PLUGIN_CONFIG_DIR": config_dir,
            "HERDR_PLUGIN_CONTEXT_JSON": '{"focused_pane_cwd": "/repo"}',
            "HERDR_BIN_PATH": "herdr-test",
        }

    def test_action_opens_palette_popup_with_source_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "config.toml").write_text('database_path = "/memory.sqlite"\n')
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                run.return_value.returncode = 0
                self.assertEqual(open_command_palette(self.action_environment(directory)), 0)
            command = run.call_args.args[0]
            self.assertIn("command-palette", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_WORKSPACE=w1", command)

    def test_missing_action_context_fails_before_popup(self):
        with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
            self.assertEqual(open_command_palette({"HERDR_PLUGIN_CONFIG_DIR": "/tmp"}), 1)
            run.assert_not_called()
