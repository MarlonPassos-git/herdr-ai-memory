"""Terminal key decoding and cancelable text prompts."""

import codecs
import os
import select
import sys
import termios

ESCAPE = b"\x1b"
_ESCAPE_TIMEOUT = 0.05
_DRAIN_TIMEOUT = 0.02


def read_text(prompt: str, stream=None, output=None) -> str:
    """Read editable text; Esc/Ctrl+C cancel and EOF raises EOFError.

    Terminal settings are restored on every exit, including inherited raw mode.
    Non-TTY input reads one line. Example: ``read_text("New workstream: ")``.
    """
    source = sys.stdin if stream is None else stream
    sink = sys.stdout if output is None else output
    if not source.isatty():
        sink.write(prompt)
        sink.flush()
        line = source.readline()
        if not line:
            raise EOFError
        return line.rstrip("\r\n")
    fd = source.fileno()
    settings = termios.tcgetattr(fd)
    try:
        mode = termios.tcgetattr(fd)
        # Handle Ctrl+C as a byte even when the popup has no foreground process
        # group to receive SIGINT. Never rely on the inherited terminal mode.
        mode[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG)
        mode[6][termios.VMIN] = 1
        mode[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, mode)
        sink.write(prompt)
        sink.flush()
        return _read_text_keys(fd, sink, source.encoding or "utf-8")
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, settings)


def _read_text_keys(fd: int, sink, encoding: str) -> str:
    characters = []
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    while True:
        key = read_keypress(fd)
        if key in {ESCAPE, b"\x03"}:
            sink.write("\n")
            sink.flush()
            raise KeyboardInterrupt
        if key in {b"\r", b"\n"}:
            sink.write("\n")
            sink.flush()
            return "".join(characters)
        if key == b"\x04":
            raise EOFError
        if key in {b"\x7f", b"\x08"}:
            if characters:
                characters.pop()
                sink.write("\b \b")
            decoder.reset()
        elif key and key >= b" ":
            character = decoder.decode(key)
            if character:
                characters.append(character)
                sink.write(character)
        sink.flush()


def read_keypress(fd: int) -> bytes:
    """Return one logical key, consuming Esc combinations whole."""

    key = os.read(fd, 1)
    if not key:
        raise EOFError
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
