"""Persist plugin-owned pane provenance without touching AI Memory storage."""

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import cast

from .errors import PluginError
from .locking import file_lock
from .models import CodexProfiles, is_codex_session_id
from .sessions import HerdrSession


@dataclass(frozen=True)
class LaunchRecord:
    """Identify where this plugin launched one workstream.

    Usage example: ``LaunchRecord("feature", "codex", "w1", "p1", "/repo")``.
    """

    workstream_name: str
    agent: str
    workspace_id: str
    pane_id: str
    checkout_root: str
    ai_memory_workspace: str | None = None
    ai_memory_project: str | None = None
    editor_pane_id: str | None = None
    herdr_session: str | None = None
    ai_memory_project_id: str | None = None
    git_repository_id: str | None = None
    codex_profiles: CodexProfiles | None = None
    codex_resume_id: str | None = None


class LaunchRegistry:
    """Store launch provenance in a plugin-owned JSON file.

    Usage example: ``LaunchRegistry(Path("launches.json")).save(record)``.
    """

    def __init__(self, path: Path, session: HerdrSession | None = None):
        self.path = path
        self.lock_path = path.with_suffix(".lock")
        self.session = session

    @property
    def session_id(self) -> str | None:
        """Return the canonical API socket identifying this registry view."""
        return self.session.socket_path if self.session else None

    def save(self, record: LaunchRecord, *, replacing: LaunchRecord | None = None) -> None:
        """Replace one checkout-local launch record atomically.

        Usage example: ``registry.save(record)``.
        """
        if self.session and record.herdr_session != self.session_id:
            raise PluginError(f"launch session {record.herdr_session!r}: expected {self.session_id!r}")
        with file_lock(self.lock_path):
            current = self._read()
            if replacing is not None:
                if (replacing not in current or
                        (replacing.herdr_session, replacing.workspace_id, replacing.pane_id, replacing.checkout_root)
                        != (record.herdr_session, record.workspace_id, record.pane_id, record.checkout_root)):
                    raise PluginError("switch workstream: expected the prior launch in the same pane")
                self._remember_profiles(replacing)
            records = [item for item in current if item != replacing and _record_key(item) != _record_key(record)
                       and not (record.ai_memory_project_id and item.ai_memory_project_id is None
                                and item.herdr_session == record.herdr_session
                                and item.checkout_root == record.checkout_root
                                and item.workstream_name == record.workstream_name
                                and (item.workspace_id, item.pane_id) == (record.workspace_id, record.pane_id))]
            records.append(record)
            self._write(records)

    def find(self, checkout_root: Path, workstream_name: str,
             project_id: str | None = None) -> LaunchRecord | None:
        """Return exact checkout/workstream provenance when recorded.

        Usage example: ``registry.find(Path.cwd(), "feature")``.
        """
        records = [item for item in self._read()
                   if (item.checkout_root, item.workstream_name) == (str(checkout_root), workstream_name)]
        if project_id is not None:
            scoped = [item for item in records if item.ai_memory_project_id == project_id]
            records = scoped or [item for item in records if item.ai_memory_project_id is None]
        if self.session:
            local = [item for item in records if item.herdr_session == self.session_id]
            legacy = [item for item in records if item.herdr_session is None]
            if not local and not legacy and records:
                raise PluginError(f"workstream {workstream_name!r}: launch belongs to another Herdr session")
            records = local or legacy
        if len(records) > 1:
            raise PluginError(f"workstream {workstream_name!r}: expected one launch in an explicit Herdr session")
        return records[0] if records else None

    def remove(self, checkout_root: Path, workstream_name: str,
               project_id: str | None = None) -> None:
        """Forget provenance after official run cancellation succeeds.

        Usage example: ``registry.remove(Path.cwd(), "feature")``.
        """
        with file_lock(self.lock_path):
            current = self._read()
            matches = [item for item in current if (item.checkout_root, item.workstream_name)
                       == (str(checkout_root), workstream_name)
                       and (self.session is None or item.herdr_session == self.session_id)
                       and (project_id is None or item.ai_memory_project_id == project_id)]
            if len(matches) > 1:
                raise PluginError("launch removal: expected an explicit Herdr session and project")
            for item in matches:
                self._remember_profiles(item)
            records = [item for item in current if item not in matches]
            if self.path.exists():
                self._write(records)

    def saved_codex_profiles(self, checkout: Path, name: str,
                             project_id: str | None) -> CodexProfiles | None:
        """Recall a selection when a workstream no longer owns a pane."""
        matches = [item for item in self._profile_history().all()
                   if (item.herdr_session, item.checkout_root, item.workstream_name, item.ai_memory_project_id)
                   == (self.session_id, str(checkout), name, project_id)]
        return matches[0].codex_profiles if matches else None

    def _profile_history(self) -> "LaunchRegistry":
        return LaunchRegistry(self.path.with_name(f"{self.path.stem}.codex-profiles.json"), self.session)

    def _remember_profiles(self, record: LaunchRecord) -> None:
        if record.agent == "codex" or record.codex_profiles is not None:
            self._profile_history().save(replace(record, codex_profiles=record.codex_profiles or CodexProfiles()))

    def for_workspace(self, workspace_id: str) -> list[LaunchRecord]:
        """Return plugin launches owned by one closed Herdr workspace.

        Usage example: ``registry.for_workspace("w1")``.
        """
        return [item for item in self.all() if item.workspace_id == workspace_id]

    def all(self) -> list[LaunchRecord]:
        """Return every plugin-owned launch; example: ``registry.all()``."""
        return [item for item in self._read() if self.session is None
                or item.herdr_session in {None, self.session_id}]

    def claim_legacy(self, record: LaunchRecord) -> LaunchRecord:
        """Attribute a legacy record only after the caller certifies its live process.

        Revalidate the exact old record under the write lock; never erase another
        executor's replacement or overwrite a session's existing launch.
        """
        if self.session is None or record.herdr_session is not None:
            raise PluginError("legacy migration: expected unscoped record and explicit session")
        replacement = cast(LaunchRecord, replace(record, herdr_session=self.session_id))
        with file_lock(self.lock_path):
            records = self._read()
            if record not in records or any(_record_key(item) == _record_key(replacement) for item in records):
                raise PluginError("legacy migration: launch changed during certification; retry")
            self._write([replacement if item == record else item for item in records])
        return replacement

    def _write(self, records: list[LaunchRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent,
                                         prefix="launches-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            try:
                json.dump([asdict(item) for item in records], handle)
                handle.flush()
                os.fsync(handle.fileno())
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def _read(self) -> list[LaunchRecord]:
        if not self.path.exists():
            return []
        try:
            values = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(values, list):
                raise ValueError("expected record array")
            records = []
            for value in values:
                profiles = value.get("codex_profiles") if isinstance(value, dict) else None
                if profiles is not None:
                    value = {**value, "codex_profiles": CodexProfiles(**profiles)}
                records.append(LaunchRecord(**value))
            for record in records:
                _validate_record(record)
            if len({_record_key(item) for item in records}) != len(records):
                raise ValueError("expected unique session/checkout/workstream records")
            return records
        except (OSError, ValueError, TypeError) as error:
            raise PluginError(f"launch registry {self.path}: expected valid record list: {error}") from error


def _validate_record(record: LaunchRecord) -> None:
    _validate_record_fields(record)
    if record.herdr_session and not Path(record.herdr_session).is_absolute():
        raise ValueError(f"herdr_session {record.herdr_session!r}: expected absolute API socket path")
    if record.codex_resume_id is not None and (
        record.agent != "codex" or not is_codex_session_id(record.codex_resume_id)
    ):
        raise ValueError("codex_resume_id: expected a canonical Codex session UUID")
    if record.ai_memory_project_id is not None:
        if str(uuid.UUID(record.ai_memory_project_id)) != record.ai_memory_project_id:
            raise ValueError("ai_memory_project_id: expected canonical UUID")
        if not record.ai_memory_workspace or not record.ai_memory_project:
            raise ValueError("ai_memory_project_id: expected workspace and project labels")


def _validate_record_fields(record: LaunchRecord) -> None:
    for field in ("workstream_name", "agent", "workspace_id", "pane_id", "checkout_root"):
        if not isinstance(getattr(record, field), str) or not getattr(record, field):
            raise ValueError(f"{field} {getattr(record, field)!r}: expected non-empty string")
    for field in ("ai_memory_workspace", "ai_memory_project", "editor_pane_id", "herdr_session",
                  "ai_memory_project_id", "git_repository_id"):
        value = getattr(record, field)
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"{field} {value!r}: expected non-empty string or null")


def _record_key(record: LaunchRecord) -> tuple[str | None, str, str, str | None]:
    return record.herdr_session, record.checkout_root, record.workstream_name, record.ai_memory_project_id
