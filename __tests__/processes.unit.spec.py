import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.processes import ProcfsInspector


def process_stat(state: str, ticks: str = "99", *, name: bytes = b"codex ) rea-ag") -> bytes:
    """Build minimum proc stat fields; example: ``process_stat("S")``."""
    fields = [state, "1", "13", *(["0"] * 16), ticks]
    return b"13 (" + name + b") " + " ".join(fields).encode("ascii") + b"\n"


class ProcfsSnapshotTests(unittest.TestCase):
    def test_snapshot_reads_identity_after_the_parenthesized_command_name(self):
        with tempfile.TemporaryDirectory() as directory:
            process_dir = Path(directory) / "13"
            process_dir.mkdir()
            (process_dir / "cmdline").write_bytes(b"codex\0resume\0")
            (process_dir / "environ").write_bytes(b"HERDR_AGENT=codex\0")
            (process_dir / "cwd").symlink_to(directory)
            inspector = ProcfsInspector(Path(directory))

            for name in (b"codex ) rea-ag", b"codex\n(\xff)"):
                with self.subTest(name=name):
                    (process_dir / "stat").write_bytes(process_stat("S", name=name))

                    snapshot = inspector.snapshot(13)

                    self.assertEqual((snapshot.pid, snapshot.parent_pid, snapshot.process_group), (13, 1, 13))
                    self.assertEqual(snapshot.start_ticks, "99")
                    self.assertEqual(snapshot.argv, ("codex", "resume"))

    def test_liveness_needs_only_stat_and_detects_exit_or_pid_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            process_dir = Path(directory) / "13"
            process_dir.mkdir()
            inspector = ProcfsInspector(Path(directory))
            for state, ticks, expected in (("S", "99", True), ("Z", "99", False),
                                           ("S", "100", False)):
                with self.subTest(state=state, ticks=ticks):
                    (process_dir / "stat").write_bytes(process_stat(state, ticks))
                    self.assertEqual(inspector.is_running(13, "99"), expected)
            (process_dir / "stat").unlink()
            self.assertFalse(inspector.is_running(13, "99"))

    def test_malformed_stat_cannot_certify_identity_or_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            process_dir = Path(directory) / "13"
            process_dir.mkdir()
            inspector = ProcfsInspector(Path(directory))
            for content in (b"13 codex S 1 13", b"13 (codex) S 1 13", process_stat("S", "unknown")):
                with self.subTest(content=content):
                    (process_dir / "stat").write_bytes(content)

                    with self.assertRaisesRegex(PluginError, "process 13.*expected readable"):
                        inspector.snapshot(13)
                    self.assertTrue(inspector.is_running(13, "99"))

    def test_unreadable_stat_does_not_claim_process_exited(self):
        with patch("herdr_ai_memory.processes._process_stat", side_effect=PermissionError):
            self.assertTrue(ProcfsInspector().is_running(13, "99"))

    def test_permission_denied_after_process_becomes_zombie_means_exited(self):
        with tempfile.TemporaryDirectory() as directory:
            process_dir = Path(directory) / "13"
            process_dir.mkdir()
            (process_dir / "cmdline").write_bytes(b"ai-memory\0run\0")
            stat_path = process_dir / "stat"
            stat_path.write_bytes(process_stat("S"))
            inspector = ProcfsInspector(Path(directory))

            def lose_access(_path):
                stat_path.write_bytes(process_stat("Z"))
                raise PermissionError(13, "Permission denied")

            with patch("herdr_ai_memory.processes._environment_values", side_effect=lose_access):
                self.assertIsNone(inspector.snapshot(13))

    def test_permission_denied_for_same_live_process_still_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            process_dir = Path(directory) / "13"
            process_dir.mkdir()
            (process_dir / "cmdline").write_bytes(b"ai-memory\0run\0")
            (process_dir / "stat").write_bytes(process_stat("S"))
            inspector = ProcfsInspector(Path(directory))
            with patch("herdr_ai_memory.processes._environment_values",
                       side_effect=PermissionError(13, "Permission denied")):
                with self.assertRaisesRegex(PluginError, "process 13.*expected readable"):
                    inspector.snapshot(13)
