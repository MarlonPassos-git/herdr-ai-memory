import io
import json
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from herdr_ai_memory.codex_profiles import prepare_profiles, require_profiles
from herdr_ai_memory.diagnostics import (
    record_failure,
    state_directory,
    summarize_failures,
)
from herdr_ai_memory.errors import PluginError


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.environment = {
            "XDG_STATE_HOME": temporary.name,
            "HERDR_AI_MEMORY_SOURCE_WORKSPACE": "w1",
            "HERDR_AI_MEMORY_SOURCE_PANE": "w1:p2",
        }
        self.directory = state_directory(self.environment)

    def fail(self, code):
        record_failure(self.environment, "restart_fresh", PluginError("test detail", code=code))

    def summary(self):
        return json.loads(summarize_failures(self.directory).read_text())

    def test_summaries_group_new_failures_and_keep_the_last_report(self):
        self.assertEqual(self.summary()["failure_count"], 0)
        self.fail("wrapper_arguments_mismatch")
        self.fail("wrapper_arguments_mismatch")
        self.fail("missing_active_run")

        first = self.summary()
        self.assertEqual(first["failure_count"], 3)
        counts = {group["code"]: group["count"] for group in first["failures"]}
        self.assertEqual(counts, {"wrapper_arguments_mismatch": 2, "missing_active_run": 1})
        self.assertEqual(first["failures"][0]["pane_id"], "w1:p2")
        self.assertEqual(self.summary(), first)

        self.fail("missing_active_run")

        second = self.summary()
        self.assertEqual(second["failure_count"], 1)
        self.assertEqual(second["failures"][0]["code"], "missing_active_run")
        self.assertNotEqual(second["last_event_id"], first["last_event_id"])
        self.assertEqual(self.summary(), second)

    def test_profile_conflicts_report_only_schema_fields_in_events_and_summary(self):
        home = Path(self.environment["XDG_STATE_HOME"])
        (home / "a.config.toml").write_text('mcp_servers.private.command = "original"')
        (home / "b.config.toml").write_text('model = "fixture"')
        profiles = prepare_profiles(home, ("a", "b"))
        path = home / f"{profiles.identifier}.config.toml"
        path.write_text('mcp_servers.private.command = "secret"\nprivate_key = "secret"')
        with self.assertRaises(PluginError) as failure:
            require_profiles(profiles)
        record_failure(self.environment, "startup_restore", failure.exception)

        event = json.loads((self.directory / "events.jsonl").read_text())
        summary = self.summary()
        for item in (event, summary["failures"][0]):
            self.assertEqual(item["profile_fields"], ["mcp_servers", "other"])
            self.assertNotIn("private", str(item))
            self.assertNotIn("secret", str(item))

    def test_summary_recovers_when_rotation_removes_its_cursor(self):
        with patch("herdr_ai_memory.diagnostics.MAX_LOG_BYTES", 280):
            self.fail("before_rotation")
            first = self.summary()
            for index in range(8):
                self.fail(f"rotated_failure_{index}")

            files = list(self.directory.glob("events*.jsonl"))
            recovered = self.summary()

        self.assertEqual(len(files), 4)
        self.assertTrue(all(path.stat().st_size <= 280 for path in files))
        self.assertTrue(recovered["cursor_expired"])
        self.assertEqual(recovered["failure_count"], len(files))
        self.assertNotEqual(recovered["last_event_id"], first["last_event_id"])
        self.assertEqual(self.summary(), recovered)

    def test_malformed_records_are_skipped_and_bad_summary_is_rebuilt(self):
        self.fail("before_corruption")
        (self.directory / "summary.json").write_text("invalid")
        with (self.directory / "events.jsonl").open("a") as events:
            events.write('{"action": "invalid"}\ntruncated')
        self.fail("after_corruption")

        self.assertEqual(self.summary()["failure_count"], 2)

    def test_unavailable_state_does_not_replace_the_command_error(self):
        self.directory.write_text("directory unavailable")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.fail("trigger")

        self.assertIn("could not store a diagnostic event", stderr.getvalue())

    def test_relative_xdg_state_uses_absolute_home(self):
        self.assertEqual(state_directory({"XDG_STATE_HOME": "relative", "HOME": "/home/test"}),
                         Path("/home/test/.local/state/herdr-ai-memory"))
