import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_ai_memory.restart_fresh import (
    confirm_restart_fresh,
    open_restart_confirmation,
)


class RestartFreshActionTests(unittest.TestCase):
    def action_environment(self, config_dir: str) -> dict[str, str]:
        context = {"focused_pane_cwd": "/repo"}
        return {
            "HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock",
            "HERDR_WORKSPACE_ID": "w1", "HERDR_TAB_ID": "t1", "HERDR_PANE_ID": "p1",
            "HERDR_PLUGIN_ID": "marlonpassos.herdr-ai-memory",
            "HERDR_PLUGIN_CONFIG_DIR": config_dir, "HERDR_PLUGIN_CONTEXT_JSON": json.dumps(context),
            "HERDR_BIN_PATH": "herdr-test",
        }

    def test_action_opens_confirmation_with_source_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "config.toml").write_text('database_path = "/memory.sqlite"\n')
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                run.return_value.returncode = 0
                self.assertEqual(open_restart_confirmation(self.action_environment(directory)), 0)
            command = run.call_args.args[0]
            self.assertIn("HERDR_AI_MEMORY_SOURCE_WORKSPACE=w1", command)
            self.assertIn("HERDR_AI_MEMORY_SOURCE_PANE=p1", command)

    def test_disabled_action_does_not_open_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            config = 'database_path = "/memory.sqlite"\n[restart_fresh_action]\nenabled = false\n'
            Path(directory, "config.toml").write_text(config)
            with patch("herdr_ai_memory.pane_actions.subprocess.run") as run:
                self.assertEqual(open_restart_confirmation(self.action_environment(directory)), 1)
                run.assert_not_called()

    def test_only_y_or_uppercase_y_confirms(self):
        for answer in ("", "n", "N", "yes", "x"):
            with self.subTest(answer=answer), patch(
                    "herdr_ai_memory.restart_fresh._restart_confirmed_run") as restart:
                self.assertEqual(confirm_restart_fresh({}, lambda _: answer), 0)
                restart.assert_not_called()
        for answer in ("y", "Y"):
            with self.subTest(answer=answer), patch(
                    "herdr_ai_memory.restart_fresh._restart_confirmed_run") as restart:
                self.assertEqual(confirm_restart_fresh({}, lambda _: answer), 0)
                restart.assert_called_once()

    def test_confirmation_names_generic_ai_agent(self):
        prompts = []
        with patch("herdr_ai_memory.restart_fresh._restart_confirmed_run"):
            self.assertEqual(confirm_restart_fresh({}, lambda prompt: prompts.append(prompt) or "n"), 0)
        self.assertEqual(prompts, ["Restart AI Agent Fresh? [y/N] "])
