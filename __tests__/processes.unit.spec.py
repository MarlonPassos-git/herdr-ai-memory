import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.processes import ProcfsInspector


def process_stat(state: str) -> list[str]:
    """Build minimum proc stat fields; example: ``process_stat("S")``."""
    fields = ["0"] * 22
    fields[2] = state
    fields[3] = "1"
    fields[4] = "13"
    fields[21] = "99"
    return fields


class ProcfsSnapshotTests(unittest.TestCase):
    def test_liveness_needs_only_stat_and_detects_exit_or_pid_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            process_dir = Path(directory) / "13"
            process_dir.mkdir()
            inspector = ProcfsInspector(Path(directory))
            for state, ticks, expected in (("S", "99", True), ("Z", "99", False),
                                           ("S", "100", False)):
                with self.subTest(state=state, ticks=ticks):
                    fields = process_stat(state)
                    fields[21] = ticks
                    (process_dir / "stat").write_text(" ".join(fields))
                    self.assertEqual(inspector.is_running(13, "99"), expected)
            (process_dir / "stat").unlink()
            self.assertFalse(inspector.is_running(13, "99"))

    def test_unreadable_stat_does_not_claim_process_exited(self):
        with patch("herdr_ai_memory.processes._process_stat", side_effect=PermissionError):
            self.assertTrue(ProcfsInspector().is_running(13, "99"))

    def test_permission_denied_after_process_becomes_zombie_means_exited(self):
        with tempfile.TemporaryDirectory() as directory:
            process_dir = Path(directory) / "13"
            process_dir.mkdir()
            (process_dir / "cmdline").write_bytes(b"ai-memory\0run\0")
            inspector = ProcfsInspector(Path(directory))
            with patch("herdr_ai_memory.processes._process_stat",
                       side_effect=[process_stat("S"), process_stat("Z")]), patch(
                           "herdr_ai_memory.processes._environment_values",
                           side_effect=PermissionError(13, "Permission denied")):
                self.assertIsNone(inspector.snapshot(13))

    def test_permission_denied_for_same_live_process_still_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            process_dir = Path(directory) / "13"
            process_dir.mkdir()
            (process_dir / "cmdline").write_bytes(b"ai-memory\0run\0")
            inspector = ProcfsInspector(Path(directory))
            with patch("herdr_ai_memory.processes._process_stat",
                       side_effect=[process_stat("S"), process_stat("S")]), patch(
                           "herdr_ai_memory.processes._environment_values",
                           side_effect=PermissionError(13, "Permission denied")):
                with self.assertRaisesRegex(PluginError, "process 13.*expected readable"):
                    inspector.snapshot(13)
