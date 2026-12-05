import os
import pty
import termios
import unittest
from io import StringIO

from herdr_ai_memory.confirmation import confirm, read_confirmation_key, wait_for_enter


class ConfirmAnswerTests(unittest.TestCase):
    def test_only_y_and_uppercase_y_confirm(self):
        for answer in ("", "n", "N", "yes", "sim", "s", "x", "esc"):
            with self.subTest(answer=answer):
                self.assertFalse(confirm("[y/N] ", lambda _: answer))
        for answer in ("y", "Y"):
            with self.subTest(answer=answer):
                self.assertTrue(confirm("[y/N] ", lambda _: answer))


class PipedAnswerTests(unittest.TestCase):
    def test_piped_line_answers_like_before(self):
        output = StringIO()
        answer = read_confirmation_key("[y/N] ", StringIO("Y\n"), output)
        self.assertEqual(answer, "Y")
        self.assertEqual(output.getvalue(), "[y/N] ")

    def test_piped_empty_line_cancels(self):
        self.assertEqual(read_confirmation_key("[y/N] ", StringIO("\n"), StringIO()), "")


class TtyAnswerTests(unittest.TestCase):
    def read_key(self, keys: bytes) -> tuple[str, str]:
        master, slave = pty.openpty()
        stream = os.fdopen(slave, "r", encoding="utf-8", errors="replace")
        output = StringIO()
        try:
            os.write(master, keys)
            answer = read_confirmation_key("[y/N] ", stream, output)
        finally:
            stream.close()
            os.close(master)
        return answer, output.getvalue()

    def test_y_key_confirms_without_enter(self):
        self.assertEqual(self.read_key(b"y"), ("y", "[y/N] y\n"))

    def test_uppercase_n_key_cancels_without_enter(self):
        self.assertEqual(self.read_key(b"N"), ("n", "[y/N] n\n"))

    def test_bare_escape_cancels(self):
        self.assertEqual(self.read_key(b"\x1b"), ("esc", "[y/N] "))

    def test_arrow_sequence_is_ignored_before_answer(self):
        self.assertEqual(self.read_key(b"\x1b[Ay"), ("y", "[y/N] y\n"))

    def test_stray_key_is_ignored_before_answer(self):
        self.assertEqual(self.read_key(b"xy"), ("y", "[y/N] y\n"))

    def test_alt_combination_is_ignored_before_answer(self):
        self.assertEqual(self.read_key(b"\x1byn"), ("n", "[y/N] n\n"))


class NoticeDismissalTests(unittest.TestCase):
    def test_terminal_events_are_ignored_until_enter_and_settings_are_restored(self):
        for events in (b"\x1b[A", b"\x1b[<35;12;8M", b"\x1b[M !!", b"\x1b[I\x1b[O", b"xy"):
            with self.subTest(events=events):
                master, slave = pty.openpty()
                stream = os.fdopen(slave, "r", encoding="utf-8")
                output = StringIO()
                settings = termios.tcgetattr(slave)
                try:
                    os.write(master, events + b"\n")
                    self.assertEqual(wait_for_enter("Press Enter to close…", stream, output), "")
                    self.assertEqual(output.getvalue(), "Press Enter to close…\n")
                    self.assertEqual(termios.tcgetattr(slave), settings)
                finally:
                    stream.close()
                    os.close(master)

    def test_escape_dismisses_without_enter(self):
        master, slave = pty.openpty()
        stream = os.fdopen(slave, "r", encoding="utf-8")
        try:
            os.write(master, b"\x1b")
            self.assertEqual(wait_for_enter("Close", stream, StringIO()), "esc")
        finally:
            stream.close()
            os.close(master)

    def test_pipe_and_eof_dismiss_without_terminal_operations(self):
        for value in ("\n", ""):
            with self.subTest(value=value):
                self.assertEqual(wait_for_enter("Close", StringIO(value), StringIO()), "")
