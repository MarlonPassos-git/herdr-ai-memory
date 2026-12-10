"""Verify saved conversations in the Codex home and checkout used for a launch."""

import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import BinaryIO

from .errors import PluginError
from .models import is_codex_session_id

_MAX_METADATA_BYTES = 1_048_576
_RPC_TIMEOUT = 5


def has_codex_session(home: Path, checkout: Path, session_id: str | None) -> bool:
    """Validate the unique active rollout and its native ID and checkout."""
    if not is_codex_session_id(session_id):
        return False
    sessions = home / "sessions"
    pattern = f"*/*/*/rollout-*-{session_id}.jsonl"
    try:
        rollouts = set(sessions.glob(pattern))
        rollouts.update(path.with_suffix("") for path in sessions.glob(f"{pattern}.zst"))
        if len(rollouts) != 1:
            return False
        path = rollouts.pop()
        if path.is_file():
            with path.open("rb") as handle:
                meta = json.loads(handle.readline(_MAX_METADATA_BYTES).decode("utf-8"))
            return (isinstance(meta, dict) and meta.get("type") == "session_meta"
                    and _matches_session(meta.get("payload"), checkout, session_id))
        compressed = path.with_suffix(".jsonl.zst")
        if not compressed.is_file():
            return False

        # Codex can read compressed metadata and reports the logical .jsonl path.
        # Require a backing file because the native index can retain absent rollouts.
        thread = _read_thread(home, checkout, session_id)
        return (_matches_session(thread, checkout, session_id) and thread.get("path") == str(path)
                and (compressed.is_file() or path.is_file()))
    except (OSError, ValueError, RuntimeError):
        return False


def _matches_session(metadata: object, checkout: Path, session_id: str) -> bool:
    return (isinstance(metadata, dict) and metadata.get("id") == session_id
            and isinstance(metadata.get("cwd"), str)
            and Path(metadata["cwd"]).resolve(strict=True) == checkout)


def _read_thread(home: Path, checkout: Path, session_id: str) -> dict:
    # Use Codex's own decoder for compressed rollouts on every supported Python version.
    try:
        client, connection = socket.socketpair()
        with client, connection, subprocess.Popen(
            ["codex", "app-server", "--stdio"], cwd=checkout,
            env={**os.environ, "CODEX_HOME": str(home)},
            stdin=connection, stdout=connection, stderr=subprocess.DEVNULL,
        ) as server:
            connection.close()
            try:
                return _read_thread_metadata(client, session_id)
            finally:
                client.close()
                try:
                    server.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    server.kill()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise PluginError("Codex conversation: could not verify the compressed session with Codex",
                          code="codex_session_unverified") from error


def _read_thread_metadata(client: socket.socket, session_id: str) -> dict:
    client.settimeout(_RPC_TIMEOUT)
    with client.makefile("rwb") as stream:
        _send(stream, {"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "herdr-ai-memory", "version": "1"},
        }})
        if "result" not in _receive(client, stream, 1):
            raise ValueError("Codex did not initialize the metadata connection")
        _send(stream, {"method": "initialized"})
        _send(stream, {"id": 2, "method": "thread/read", "params": {
            "threadId": session_id, "includeTurns": False,
        }})
        reply = _receive(client, stream, 2)
        result = reply.get("result")
        thread = result.get("thread") if isinstance(result, dict) else None
        if not isinstance(thread, dict):
            raise ValueError("Codex did not return thread metadata")
        return thread


def _send(stream: BinaryIO, message: dict) -> None:
    stream.write(json.dumps(message).encode() + b"\n")
    stream.flush()


def _receive(client: socket.socket, stream: BinaryIO, request_id: int) -> dict:
    deadline = time.monotonic() + _RPC_TIMEOUT
    while (remaining := deadline - time.monotonic()) > 0:
        client.settimeout(remaining)
        line = stream.readline(_MAX_METADATA_BYTES)
        if not line.endswith(b"\n"):
            raise ValueError("missing or oversized Codex metadata response")
        response = json.loads(line)
        if isinstance(response, dict) and response.get("id") == request_id:
            return response
    raise TimeoutError("Codex metadata response timed out")
