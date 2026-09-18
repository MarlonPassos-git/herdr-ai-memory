"""Persist plugin-owned pane provenance without touching AI Memory storage."""

from dataclasses import asdict, dataclass
import json
from pathlib import Path

from .errors import PluginError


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


class LaunchRegistry:
    """Store launch provenance in a plugin-owned JSON file.

    Usage example: ``LaunchRegistry(Path("launches.json")).save(record)``.
    """

    def __init__(self, path: Path):
        self.path = path

    def save(self, record: LaunchRecord) -> None:
        """Replace one checkout-local launch record atomically.

        Usage example: ``registry.save(record)``.
        """
        records = [item for item in self._read() if _record_key(item) != _record_key(record)]
        records.append(record)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps([asdict(item) for item in records]), encoding="utf-8")
        temporary.replace(self.path)

    def find(self, checkout_root: Path, workstream_name: str) -> LaunchRecord | None:
        """Return exact checkout/workstream provenance when recorded.

        Usage example: ``registry.find(Path.cwd(), "feature")``.
        """
        expected = (str(checkout_root), workstream_name)
        return next((item for item in self._read() if _record_key(item) == expected), None)

    def remove(self, checkout_root: Path, workstream_name: str) -> None:
        """Forget provenance after official run cancellation succeeds.

        Usage example: ``registry.remove(Path.cwd(), "feature")``.
        """
        expected = (str(checkout_root), workstream_name)
        records = [item for item in self._read() if _record_key(item) != expected]
        if self.path.exists():
            self.path.write_text(json.dumps([asdict(item) for item in records]), encoding="utf-8")

    def for_workspace(self, workspace_id: str) -> list[LaunchRecord]:
        """Return plugin launches owned by one closed Herdr workspace.

        Usage example: ``registry.for_workspace("w1")``.
        """
        return [item for item in self._read() if item.workspace_id == workspace_id]

    def all(self) -> list[LaunchRecord]:
        """Return every plugin-owned launch; example: ``registry.all()``."""
        return self._read()

    def _read(self) -> list[LaunchRecord]:
        if not self.path.exists():
            return []
        try:
            values = json.loads(self.path.read_text(encoding="utf-8"))
            return [LaunchRecord(**value) for value in values]
        except (OSError, ValueError, TypeError) as error:
            raise PluginError(f"launch registry {self.path}: expected valid record list: {error}") from error


def _record_key(record: LaunchRecord) -> tuple[str, str]:
    return record.checkout_root, record.workstream_name
