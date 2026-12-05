import unittest

from herdr_ai_memory.agents import (
    agent_kind,
    canonical_harness,
    harness_label,
    harness_name,
    resolve_picker_harnesses,
)
from herdr_ai_memory.errors import PluginError


class AgentValidationTests(unittest.TestCase):
    def test_alias_resolves_to_official_harness(self):
        """Official aliases resolve to one managed harness."""

        self.assertEqual(canonical_harness("claude-code"), "claude")

    def test_harness_name_and_agent_kind_bridge_ai_memory_kinds(self):
        """Plugin harness names and AI Memory agent kinds round-trip."""

        self.assertEqual(harness_name("open-code"), "opencode")
        self.assertEqual(harness_name("claude-code"), "claude")
        self.assertEqual(harness_name("gemini-cli"), "gemini-cli")
        self.assertEqual(agent_kind("opencode"), "open-code")
        self.assertEqual(agent_kind("open-code"), "open-code")
        self.assertEqual(agent_kind("claude-code"), "claude-code")
        self.assertEqual(agent_kind("kimi"), "kimi-code")
        self.assertEqual(agent_kind("codex"), "codex")
        self.assertEqual(agent_kind("gemini-cli"), "gemini-cli")

    def test_unknown_harness_names_offending_value(self):
        """Unknown agent errors identify offending value."""
        with self.assertRaisesRegex(PluginError, "unknown-agent"):
            canonical_harness("unknown-agent")

    def test_picker_harnesses_include_only_detected_executables(self):
        installed = {"claude", "codex"}
        found = resolve_picker_harnesses(
            (), "codex", finder=lambda executable: executable if executable in installed else None,
        )
        self.assertEqual(found, ("claude", "codex"))

    def test_configured_allowlist_rejects_other_preferred_harness(self):
        with self.assertRaisesRegex(PluginError, "configured agents"):
            resolve_picker_harnesses(
                ("codex",), "codex", "claude",
                finder=lambda executable: f"/bin/{executable}",
            )

    def test_missing_picker_harnesses_report_expected_executables(self):
        with self.assertRaisesRegex(PluginError, "codex"):
            resolve_picker_harnesses((), "codex", auto_detect=False, finder=lambda _: None)

    def test_harness_label_rejects_unknown_agent(self):
        self.assertEqual(harness_label("codex"), "Codex")
        with self.assertRaisesRegex(PluginError, "unknown"):
            harness_label("unknown")
