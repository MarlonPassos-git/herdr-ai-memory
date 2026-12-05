import tempfile
import unittest
from pathlib import Path

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import PluginConfig
from herdr_ai_memory.preflight import (
    require_database,
    require_executables,
    require_runtime_context,
)


class PreflightTests(unittest.TestCase):
    def test_all_required_tools_include_selected_agent(self):
        seen = []
        require_executables("codex", finder=lambda name: seen.append(name) or f"/bin/{name}")
        self.assertEqual(set(seen), {"herdr", "fzf", "nvim", "ai-memory", "codex"})

    def test_missing_tools_name_offending_values(self):
        """Missing executable appears in actionable failure."""
        with self.assertRaisesRegex(PluginError, "fzf"):
            require_executables("codex", finder=lambda name: None if name == "fzf" else name)

    def test_authoritative_herdr_path_does_not_require_literal_name(self):
        seen = []
        require_executables("codex", "/opt/herdr", lambda name: seen.append(name) or name)
        self.assertIn("/opt/herdr", seen)
        self.assertNotIn("herdr", seen)

    def test_runtime_context_requires_all_explicit_values(self):
        with self.assertRaisesRegex(PluginError, "expected pane, tab, workspace"):
            require_runtime_context({})
        with tempfile.TemporaryDirectory() as directory:
            found = require_runtime_context({
                "HERDR_AI_MEMORY_SOURCE_PANE": "p1", "HERDR_AI_MEMORY_SOURCE_TAB": "t1",
                "HERDR_AI_MEMORY_SOURCE_WORKSPACE": "w1",
                "HERDR_AI_MEMORY_SOURCE_CWD": directory,
            })
            self.assertEqual(found[:3], ("p1", "t1", "w1"))

    def test_database_must_exist(self):
        """Missing configured database blocks layout changes."""
        with self.assertRaisesRegex(PluginError, "expected existing SQLite file"):
            require_database(PluginConfig(Path("/missing/memory.sqlite")))
