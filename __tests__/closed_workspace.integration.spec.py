import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.closed_workspace import handle_workspace_closed
from herdr_ai_memory.models import PluginConfig
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry


class ClosedWorkspaceTests(unittest.TestCase):
    def environment(self, directory, event="workspace.closed", workspace_id="w1"):
        """Build one official Herdr event environment."""
        payload = {"event": "workspace_closed", "data": {
            "type": "workspace_closed", "workspace_id": workspace_id,
        }}
        return {"HERDR_SOCKET_PATH": "/tmp/herdr-tests.sock", "HERDR_PLUGIN_EVENT": event, "HERDR_PLUGIN_EVENT_JSON": json.dumps(payload),
                "HERDR_PLUGIN_CONFIG_DIR": directory}

    def test_explicit_workspace_close_releases_only_matching_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = LaunchRegistry(root / "launches.json")
            registry.save(LaunchRecord("one", "codex", "w1", "w1:p1", "/one", herdr_session="/tmp/herdr-tests.sock"))
            registry.save(LaunchRecord("two", "codex", "w2", "w2:p1", "/two", herdr_session="/tmp/herdr-tests.sock"))
            released = []
            with patch("herdr_ai_memory.closed_workspace.load_config", return_value=PluginConfig(root / "memory.sqlite")), \
                 patch("herdr_ai_memory.closed_workspace._release_record", side_effect=lambda record, *args: released.append(record.workstream_name)):
                status = handle_workspace_closed(self.environment(directory))
            self.assertEqual((status, released), (0, ["one"]))

    def test_detach_or_window_close_without_official_event_cannot_release(self):
        with tempfile.TemporaryDirectory() as directory:
            releaser = Mock()
            with patch("herdr_ai_memory.closed_workspace._release_workspace_records", releaser):
                status = handle_workspace_closed(self.environment(directory, event="window.closed"))
            self.assertEqual(status, 1)
            releaser.assert_not_called()

    def test_malformed_event_fails_before_any_release(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = self.environment(directory)
            environment["HERDR_PLUGIN_EVENT_JSON"] = "not-json"
            with patch("herdr_ai_memory.closed_workspace._release_workspace_records") as releaser:
                self.assertEqual(handle_workspace_closed(environment), 1)
            releaser.assert_not_called()

    def test_flat_payload_is_rejected_instead_of_guessing_workspace_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = self.environment(directory)
            environment["HERDR_PLUGIN_EVENT_JSON"] = json.dumps({
                "type": "workspace_closed", "workspace_id": "w1",
            })
            with patch("herdr_ai_memory.closed_workspace._release_workspace_records") as releaser:
                self.assertEqual(handle_workspace_closed(environment), 1)
            releaser.assert_not_called()
