import io
import subprocess
import unittest
import tempfile
from unittest.mock import Mock

from herdr_ai_memory.ai_memory_api import AiMemoryRunClient
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import ActiveRunIdentity
from pathlib import Path


class FakeResponse:
    def __init__(self, payload):
        """Hold one HTTP payload behind context-manager protocol."""
        self.payload = payload

    def __enter__(self):
        """Return readable response."""
        return io.BytesIO(self.payload)

    def __exit__(self, *unused):
        """Leave response without suppressing failures."""
        return False


class ApiTests(unittest.TestCase):
    def identity(self):
        """Build deterministic official run identity."""
        return ActiveRunIdentity("r1", "w1", "codex", "host:1", Path("/repo"), "repo", "tree")

    def test_get_identity_precedes_official_cancel(self):
        requests = []
        status = b'{"run_id":"r1","workstream_id":"w1","agent":"codex","state":"active"}'
        payloads = iter([status, b""])
        opener = lambda request, timeout: requests.append((request.method, request.full_url, timeout)) or FakeResponse(next(payloads))
        AiMemoryRunClient({}, opener).cancel(self.identity(), "http://memory")
        self.assertEqual([item[0] for item in requests], ["GET", "POST"])
        self.assertTrue(requests[1][1].endswith("/workstream/runs/r1/cancel"))

    def test_remote_identity_mismatch_refuses_cancel(self):
        payload = b'{"run_id":"other","workstream_id":"w1","agent":"codex","state":"active"}'
        client = AiMemoryRunClient({}, lambda *args, **kwargs: FakeResponse(payload))
        with self.assertRaisesRegex(PluginError, "expected"):
            client.cancel(self.identity(), "http://memory")

    def test_database_local_config_supplies_server_and_bearer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "db/memory.sqlite"
            database.parent.mkdir()
            database.touch()
            (root / "config.toml").write_text('server_url = "http://configured"\n[auth]\nbearer_token = "secret"\n')
            requests = []
            status = b'{"run_id":"r1","workstream_id":"w1","agent":"codex","state":"active"}'
            payloads = iter([status, b""])
            opener = lambda request, timeout: requests.append(request) or FakeResponse(next(payloads))
            AiMemoryRunClient({}, opener, database).cancel(self.identity())
            self.assertTrue(requests[0].full_url.startswith("http://configured/"))
            self.assertEqual(requests[0].get_header("Authorization"), "Bearer secret")

    def test_v2_stored_hook_token_supplies_bearer_without_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "db/memory.sqlite"
            database.parent.mkdir()
            database.touch()
            (root / "auth-token").write_text("stored-secret\n")
            requests = []
            status = b'{"run_id":"r1","workstream_id":"w1","agent":"codex","state":"active"}'
            payloads = iter([status, b""])
            opener = lambda request, timeout: requests.append(request) or FakeResponse(next(payloads))
            AiMemoryRunClient({}, opener, database).cancel(self.identity())
            self.assertEqual(requests[0].get_header("Authorization"), "Bearer stored-secret")

    def test_environment_bearer_precedes_v2_stored_hook_token(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "db/memory.sqlite"
            database.parent.mkdir()
            database.touch()
            (root / "auth-token").write_text("stored-secret\n")
            requests = []
            status = b'{"run_id":"r1","workstream_id":"w1","agent":"codex","state":"active"}'
            payloads = iter([status, b""])
            opener = lambda request, timeout: requests.append(request) or FakeResponse(next(payloads))
            client = AiMemoryRunClient({"AI_MEMORY_AUTH_TOKEN": "environment-secret"}, opener, database)
            client.cancel(self.identity())
            self.assertEqual(requests[0].get_header("Authorization"), "Bearer environment-secret")

    def test_exact_native_session_is_finalized_in_explicit_scope(self):
        commands = []
        runner = lambda command, **options: (
            commands.append((command, options)) or subprocess.CompletedProcess(command, 0, "{}", "")
        )
        identity = ActiveRunIdentity(
            "r1", "w1", "codex", "host:1", Path("/repo"), "repo", "tree", "session-1",
        )
        finalized = AiMemoryRunClient({}, runner=runner).finalize_session(
            identity, "default", "project",
        )
        self.assertTrue(finalized)
        self.assertEqual(commands[0][0], [
            "ai-memory", "finalize-session", "--agent", "codex", "--workspace", "default",
            "--project", "project", "--session-id", "session-1", "--json",
        ])

    def test_missing_native_session_skips_finalization(self):
        runner = Mock()
        self.assertFalse(AiMemoryRunClient({}, runner=runner).finalize_session(
            self.identity(), "default", "project",
        ))
        runner.assert_not_called()

    def test_remote_identity_matches_ai_memory_agent_kind(self):
        requests = []
        status = b'{"run_id":"r1","workstream_id":"w1","agent":"open-code","state":"active"}'
        payloads = iter([status, b""])
        opener = lambda request, timeout: requests.append(request.method) or FakeResponse(next(payloads))
        identity = ActiveRunIdentity("r1", "w1", "opencode", "host:1", Path("/repo"), "repo", "tree")
        AiMemoryRunClient({}, opener).cancel(identity, "http://memory")
        self.assertEqual(requests, ["GET", "POST"])

    def test_finalize_session_sends_ai_memory_agent_kind(self):
        commands = []
        runner = lambda command, **options: (
            commands.append(command) or subprocess.CompletedProcess(command, 0, "{}", "")
        )
        identity = ActiveRunIdentity(
            "r1", "w1", "opencode", "host:1", Path("/repo"), "repo", "tree", "session-1",
        )
        self.assertTrue(AiMemoryRunClient({}, runner=runner).finalize_session(
            identity, "default", "project",
        ))
        self.assertEqual(commands[0], [
            "ai-memory", "finalize-session", "--agent", "open-code", "--workspace", "default",
            "--project", "project", "--session-id", "session-1", "--json",
        ])
