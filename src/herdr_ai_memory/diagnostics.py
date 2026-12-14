"""Persist bounded local diagnostics without storing raw terminal output."""

import json
import os
import re
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .codex_profiles import ProfileConflict
from .errors import PluginError
from .locking import file_lock

MAX_LOG_BYTES = 256 * 1024
LOG_COPIES = 4
SUMMARY_NAME = "summary.json"
GROUP_FIELDS = ("action", "code", "herdr_session", "workspace_id", "pane_id", "workstream")
_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}")


def state_directory(environment: Mapping[str, str]) -> Path | None:
    """Resolve the diagnostics directory from the process's XDG environment."""
    state = Path(environment.get("XDG_STATE_HOME", ""))
    home = Path(environment.get("HOME", ""))
    if state.is_absolute():
        return state / "herdr-ai-memory"
    if home.is_absolute():
        return home / ".local/state/herdr-ai-memory"
    return None


def record_failure(environment: Mapping[str, str], action: str, error: Exception, *,
                   workspace_id: str | None = None, pane_id: str | None = None,
                   workstream: str | None = None) -> None:
    """Record safe failure metadata before the command reports the error to its caller."""
    directory = state_directory(environment)
    if directory is None:
        return
    code = error.code if isinstance(error, PluginError) else None
    fallback = "os_error" if isinstance(error, OSError) else "plugin_error"
    event = {
        "id": uuid4().hex,
        "timestamp": _timestamp(),
        "level": "error",
        "action": action,
        "code": code if _valid_identifier(code) else fallback,
    }
    if isinstance(error, ProfileConflict):
        event["profile_fields"] = sorted(error.fields)
    context = {
        "herdr_session": environment.get("HERDR_SESSION"),
        "workspace_id": workspace_id or _environment_identity(environment, "WORKSPACE"),
        "pane_id": pane_id or _environment_identity(environment, "PANE"),
        "workstream": workstream,
    }
    event.update({key: value for key, value in context.items() if _valid_identifier(value)})
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with file_lock(directory / "events.lock", timeout=1):
            _append(directory, event)
    except (OSError, PluginError):
        print("herdr-ai-memory: could not store a diagnostic event", file=sys.stderr)


def summarize_failures(directory: Path) -> Path:
    """Atomically summarize new events since the last successful report.

    Keep the last report available across runs with no new events. If rotation
    has removed the cursor, report every event still available.
    """
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    summary_path = directory / SUMMARY_NAME
    with file_lock(directory / "events.lock"):
        previous = _read_summary(summary_path)
        events = _read_events(directory)
        last_id = previous.get("last_event_id") if previous is not None else None
        cursor = next((index for index, event in enumerate(events) if event["id"] == last_id), -1)
        new_events = events[cursor + 1:]
        if new_events or previous is None:
            summary = {
                "generated_at": _timestamp(),
                "failure_count": len(new_events),
                "last_event_id": new_events[-1]["id"] if new_events else None,
                "cursor_expired": last_id is not None and cursor == -1,
                "failures": _group(new_events),
            }
            _write_summary(summary_path, summary)
    return summary_path


def _timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _valid_identifier(value: object) -> bool:
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _environment_identity(environment: Mapping[str, str], kind: str) -> str | None:
    return (environment.get(f"HERDR_AI_MEMORY_SOURCE_{kind}")
            or environment.get(f"HERDR_ACTIVE_{kind}_ID")
            or environment.get(f"HERDR_{kind}_ID"))


def _log_path(directory: Path, generation: int = 0) -> Path:
    suffix = f".{generation}" if generation else ""
    return directory / f"events{suffix}.jsonl"


def _append(directory: Path, event: dict) -> None:
    encoded = (json.dumps(event, separators=(",", ":")) + "\n").encode("utf-8")
    path = _log_path(directory)
    if path.exists() and path.stat().st_size + len(encoded) + 1 > MAX_LOG_BYTES:
        for generation in range(LOG_COPIES - 1, 0, -1):
            older = _log_path(directory, generation - 1)
            if older.exists():
                older.replace(_log_path(directory, generation))
    descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "a+b") as stream:
        if stream.seek(0, os.SEEK_END):
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                stream.write(b"\n")
        stream.write(encoded)


def _read_summary(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return value if isinstance(value, dict) and "last_event_id" in value else None


def _read_events(directory: Path) -> list[dict]:
    events = []
    for generation in reversed(range(LOG_COPIES)):
        path = _log_path(directory, generation)
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if (isinstance(event, dict)
                    and all(_valid_identifier(event.get(field)) for field in ("id", "action", "code"))
                    and isinstance(event.get("timestamp"), str)
                    and all(field not in event or _valid_identifier(event[field])
                            for field in GROUP_FIELDS[2:])):
                events.append(event)
    return events


def _group(events: list[dict]) -> list[dict]:
    groups = {}
    for event in events:
        key = tuple(event.get(field) for field in GROUP_FIELDS)
        fields = dict(zip(GROUP_FIELDS, key))
        group = groups.setdefault(key, {**fields, "count": 0, "first_seen": event["timestamp"]})
        changed = event.get("profile_fields")
        if isinstance(changed, list) and changed and all(_valid_identifier(item) for item in changed):
            group["profile_fields"] = sorted(set(group.get("profile_fields", ())).union(changed))
        group["count"] += 1
        group["last_seen"] = event["timestamp"]
    return list(groups.values())


def _write_summary(path: Path, summary: dict) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(summary, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
