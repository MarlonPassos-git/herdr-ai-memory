import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_ai_memory.codex_sessions import has_codex_session

SESSION_ID = "12345678-1234-1234-1234-123456789abc"


class CodexSessionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.home = root / "codex"
        self.checkout = root / "checkout"
        self.checkout.mkdir()
        self.rollout = self.home / "sessions" / "2026" / "12" / "10" / f"rollout-test-{SESSION_ID}.jsonl"
        self.rollout.parent.mkdir(parents=True)
        self.compressed = self.rollout.with_suffix(".jsonl.zst")
        self.metadata = {"id": SESSION_ID, "cwd": str(self.checkout), "path": str(self.rollout)}

    def test_plain_rollout_takes_precedence_over_its_compressed_sibling(self):
        self.compressed.touch()
        self.rollout.write_text(json.dumps({"type": "session_meta", "payload": self.metadata}) + "\n")

        with patch("herdr_ai_memory.codex_sessions._read_thread") as read:
            self.assertTrue(has_codex_session(self.home, self.checkout, SESSION_ID))
            read.assert_not_called()

    def test_compressed_rollout_requires_matching_native_id_checkout_and_path(self):
        self.compressed.touch()
        for metadata, expected in (
            (self.metadata, True),
            ({**self.metadata, "id": "other"}, False),
            ({**self.metadata, "cwd": str(self.home)}, False),
            ({**self.metadata, "path": str(self.home / "archived_sessions" / self.rollout.name)}, False),
        ):
            with self.subTest(metadata=metadata):
                with patch("herdr_ai_memory.codex_sessions._read_thread", return_value=metadata) as read:
                    self.assertEqual(has_codex_session(self.home, self.checkout, SESSION_ID), expected)
                    read.assert_called_once_with(self.home, self.checkout, SESSION_ID)

    def test_native_index_cannot_certify_a_removed_rollout(self):
        self.compressed.touch()

        def read(*args):
            self.compressed.unlink()
            return self.metadata

        with patch("herdr_ai_memory.codex_sessions._read_thread", side_effect=read):
            self.assertFalse(has_codex_session(self.home, self.checkout, SESSION_ID))

    def test_duplicate_active_rollouts_are_rejected_before_native_lookup(self):
        self.compressed.touch()
        duplicate = self.rollout.with_name(f"rollout-duplicate-{SESSION_ID}.jsonl.zst")
        duplicate.touch()

        with patch("herdr_ai_memory.codex_sessions._read_thread") as read:
            self.assertFalse(has_codex_session(self.home, self.checkout, SESSION_ID))
            read.assert_not_called()
