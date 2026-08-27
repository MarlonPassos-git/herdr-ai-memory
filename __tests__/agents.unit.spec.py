import unittest

from herdr_ai_memory.agents import canonical_harness
from herdr_ai_memory.errors import PluginError


class AgentValidationTests(unittest.TestCase):
    def test_alias_resolves_to_official_harness(self):
        """Official aliases resolve to one managed harness."""

        self.assertEqual(canonical_harness("claude-code"), "claude")

    def test_unknown_harness_names_offending_value(self):
        """Unknown agent errors identify offending value."""
        with self.assertRaisesRegex(PluginError, "unknown-agent"):
            canonical_harness("unknown-agent")
