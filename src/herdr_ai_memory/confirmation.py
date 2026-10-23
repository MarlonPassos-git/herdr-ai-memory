"""Single-key y/n confirmation prompts shared by popups and the picker."""

from collections.abc import Callable
import os
import select
import sys
import termios

YES_KEYS = frozenset({"y", "Y"})
ESCAPE = b"\x1b"
_ESCAPE_TIMEOUT = 0.05
_DRAIN_TIMEOUT = 0.02


def confirm(prompt: str, reader: Callable[[str], str] | None = None) -> bool:
    """Return whether the prompt was answered with y/Y.

    Usage example: ``confirm("[y/N] ", lambda _: "y")``.
    """
    read = read_confirmation_key if reader is None else reader
    return read(prompt) in YES_KEYS


def read_confirmation_key(prompt: str, stream=None, output=None) -> str:
    """Read one accepted key without waiting for Enter.

    Accepts y/Y to confirm, n/N to cancel and Esc to cancel; other keys and
    escape sequences are ignored. Non-TTY streams fall back to one line answer
    so piped input keeps working. Usage example: ``read_confirmation_key("[y/N] ")``.
    """
    source = sys.stdin if stream is None else stream
    sink = sys.stdout if output is None else output
    sink.write(prompt)
    sink.flush()
    if not source.isatty():
        return _read_line_answer(source)
    try:
        return _read_tty_answer(source.fileno(), sink, {b"y": "y", b"Y": "y", b"n": "n", b"N": "n"})
    except (OSError, ValueError):
        return _read_line_answer(source)


def _read_line_answer(stream) -> str:
    """Read one line answer for non-TTY streams and injected readers."""

    try:
        return stream.readline().strip()
    except (KeyboardInterrupt, OSError):
        return "esc"


def wait_for_enter(prompt: str, stream=None, output=None) -> str:
    """Dismiss a notice with Enter or Esc without echoing terminal events.

    Mouse, arrow, and focus escape sequences are consumed whole. Non-TTY
    streams read one line. Usage example: ``wait_for_enter("Press Enter to close…")``.
    """
    source = sys.stdin if stream is None else stream
    sink = sys.stdout if output is None else output
    sink.write(prompt)
    sink.flush()
    if not source.isatty():
        return _read_line_answer(source)
    try:
        return _read_tty_answer(source.fileno(), sink, {b"\r": "", b"\n": ""})
    except (OSError, ValueError):
        return "esc"


def _read_tty_answer(fd: int, sink, answers: dict[bytes, str]) -> str:
    """Read accepted keys in cbreak mode, ignoring terminal event sequences."""

    settings = termios.tcgetattr(fd)
    try:
        mode = termios.tcgetattr(fd)
        mode[3] &= ~(termios.ICANON | termios.ECHO)
        mode[6][termios.VMIN] = 1
        mode[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, mode)
        while True:
            key = _read_keypress(fd)
            if key in answers:
                answer = answers[key]
                _echo(sink, answer)
                return answer
            if key == ESCAPE:
                return "esc"
    except KeyboardInterrupt:
        return "esc"
    finally:
        # TCSAFLUSH drops type-ahead so the next tool (fzf, a relaunch) never
        # consumes a leftover key from the answered prompt.
        termios.tcsetattr(fd, termios.TCSAFLUSH, settings)


def _read_keypress(fd: int) -> bytes:
    """Return one logical key, consuming Esc combinations whole."""

    key = os.read(fd, 1)
    if key != ESCAPE:
        return key
    following = _read_byte(fd, _ESCAPE_TIMEOUT)
    if following is None:
        return key
    _discard_escape_tail(fd, following)
    return b""


def _discard_escape_tail(fd: int, first: bytes) -> None:
    """Consume one Esc combination after its first byte, ignoring it whole."""

    if first == b"O":
        _read_bytes(fd, 1)
        return
    if first != b"[":
        return
    previous = b"["
    while True:
        byte = _read_byte(fd, _DRAIN_TIMEOUT)
        if byte is None:
            return
        if 0x40 <= byte[0] <= 0x7E:
            if byte == b"M" and previous == b"[":
                _read_bytes(fd, 3)
            return
        previous = byte


def _read_bytes(fd: int, count: int) -> None:
    """Read and discard the pending bytes of a terminal escape payload."""

    for _ in range(count):
        if _read_byte(fd, _DRAIN_TIMEOUT) is None:
            return


def _read_byte(fd: int, timeout: float) -> bytes | None:
    """Read one byte when it arrives within the timeout."""

    if not select.select([fd], [], [], timeout)[0]:
        return None
    return os.read(fd, 1) or None


def _echo(sink, answer: str) -> None:
    """Echo the accepted key so the prompt line closes like input() did."""

    sink.write(f"{answer}\n")
    sink.flush()
