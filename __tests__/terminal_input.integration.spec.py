import os
import pty
import termios
import tty
import unittest
from io import StringIO

from herdr_ai_memory.terminal_input import read_text


class TextPromptTests(unittest.TestCase):
    def read_keys(self, keys, expected_error=None, raw=False):
        master, slave = pty.openpty()
        stream = os.fdopen(slave, "r", encoding="utf-8")
        output = StringIO()
        try:
            if raw:
                tty.setraw(slave)
            settings = termios.tcgetattr(slave)

            # The prompt is flushed only after its input mode is ready. This
            # also lets Ctrl+C arrive as a real key in canonical-mode tests.
            class PromptOutput(StringIO):
                sent = False

                def flush(self):
                    if not self.sent:
                        self.sent = True
                        os.write(master, keys)
                    super().flush()

            output = PromptOutput()
            if expected_error:
                with self.assertRaises(expected_error):
                    read_text("Name: ", stream, output)
                answer = None
            else:
                answer = read_text("Name: ", stream, output)
            self.assertEqual(termios.tcgetattr(slave), settings)
            return answer, output.getvalue()
        finally:
            stream.close()
            os.close(master)

    def test_escape_and_ctrl_c_cancel_partial_name_without_enter(self):
        for raw in (False, True):
            for key in (b"\x1b", b"\x03"):
                with self.subTest(raw=raw, key=key):
                    self.read_keys(b"partial" + key, KeyboardInterrupt, raw)

    def test_enter_submits_edited_name_and_ignores_terminal_events(self):
        for raw in (False, True):
            with self.subTest(raw=raw):
                answer, output = self.read_keys(
                    b"featurx\x7fe\x1b[A\x1b[<35;12;8M\r", raw=raw,
                )
                self.assertEqual(answer, "feature")
                self.assertNotIn("[A", output)
                self.assertNotIn("35;12", output)

    def test_unicode_input_survives_backspace(self):
        answer, _ = self.read_keys("café\x7fe\r".encode())
        self.assertEqual(answer, "cafe")

    def test_ctrl_d_cancels_and_restores_settings(self):
        self.read_keys(b"\x04", EOFError)

    def test_pipe_reads_line_and_reports_eof(self):
        self.assertEqual(read_text("Name: ", StringIO("feature\n"), StringIO()), "feature")
        with self.assertRaises(EOFError):
            read_text("Name: ", StringIO(), StringIO())
