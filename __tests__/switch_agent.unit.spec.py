import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_ai_memory.switch_agent import (
    choose_switch_agent,
    open_switch_agent,
    render_switch_agent_rows,
    switch_agent_fzf_arguments,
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


class SwitchAgentChoiceTests(unittest.TestCase):
    def test_render_marks_current_agent(self):
        rows = render_switch_agent_rows(("codex", "claude"), "codex")
        self.assertIn("(current)", rows[0])
        self.assertNotIn("(current)", rows[1])

    def test_fzf_contract_expects_fresh_toggle(self):
        arguments = " ".join(switch_agent_fzf_arguments())
        self.assertIn("--expect=enter,f", arguments)
        self.assertIn("Fresh: OFF", arguments)
        self.assertIn("start:pos(1)", arguments)
        self.assertIn("--prompt=Switch agent> ", " ".join(switch_agent_fzf_arguments()))

    def test_choose_switches_fresh_on_with_f_key(self):
        executor = QueueExecutor([
            "f\ncodex\tCodex (current)\n", "enter\nclaude\tClaude Code\n",
        ])
        self.assertEqual(choose_switch_agent(("codex", "claude"), "codex", executor),
                         ("claude", True))

    def test_choose_keeps_fresh_off_by_default(self):
        executor = QueueExecutor(["enter\nclaude\tClaude Code\n"])
        self.assertEqual(choose_switch_agent(("codex", "claude"), "codex", executor),
                         ("claude", False))

    def test_choose_cancel_returns_none(self):
        self.assertIsNone(choose_switch_agent(("codex", "claude"), "codex", QueueExecutor([(130, "")])))


class SwitchAgentActionTests(unittest.TestCase):
    def action_environment(self, config_dir: str) -> dict[str, str]:
        return {
            "HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock",
            "HERDR_WORKSPACE_ID": "w1", "HERDR_TAB_ID": "t1", "HERDR_PANE_ID": "p1",
            "HERDR_PLUGIN_ID": "marlonpassos.herdr-ai-memory",
            "HERDR_PLUGIN_CONFIG_DIR": config_dir,
            "HERDR_PLUGIN_CONTEXT_JSON": '{"focused_pane_cwd": "/repo"}',
            "HERDR_BIN_PATH": "herdr-test",
        }

    def test_action_opens_switch_popup_with_source_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "config.toml").write_text('database_path = "/memory.sqlite"\n')
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                run.return_value.returncode = 0
                self.assertEqual(open_switch_agent(self.action_environment(directory)), 0)
            command = run.call_args.args[0]
            self.assertIn("switch-agent-confirm", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_WORKSPACE=w1", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_PANE=p1", command)

    def test_disabled_action_does_not_open_popup(self):
        with tempfile.TemporaryDirectory() as directory:
            config = 'database_path = "/memory.sqlite"\n[switch_agent_action]\nenabled = false\n'
            Path(directory, "config.toml").write_text(config)
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                self.assertEqual(open_switch_agent(self.action_environment(directory)), 1)
                run.assert_not_called()

    def test_missing_action_context_fails_before_popup(self):
        with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
            self.assertEqual(open_switch_agent({"HERDR_PLUGIN_CONFIG_DIR": "/tmp"}), 1)
            run.assert_not_called()
