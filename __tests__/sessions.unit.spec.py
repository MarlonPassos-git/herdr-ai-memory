import subprocess
import tempfile
import unittest
from pathlib import Path

from herdr_ai_memory.commands import HerdrClient
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.sessions import (
    HerdrSession,
    automatic_session_name,
    session_context,
)


class SessionTests(unittest.TestCase):
    def test_socket_precedes_inherited_session_and_preserves_agent_environment(self):
        env = {"HERDR_SOCKET_PATH": "/tmp/actual/herdr.sock", "HERDR_SESSION": "wrong",
               "AI_MEMORY_SERVER_URL": "http://memory.test", "PATH": "/bin"}
        session = session_context("herdr", env)
        calls = []

        def execute(command, **options):
            calls.append((command, options))
            return subprocess.CompletedProcess(command, 0, '{"result":{}}', '')

        target = HerdrSession("chosen", "/tmp/chosen/herdr.sock")
        HerdrClient("herdr", execute, target, env).focus_workspace("w1")
        self.assertEqual(session.socket_path, "/tmp/actual/herdr.sock")
        self.assertEqual(calls[0][1]["env"]["HERDR_SOCKET_PATH"], target.socket_path)
        self.assertEqual(calls[0][1]["env"]["HERDR_SESSION"], target.name)
        self.assertEqual(calls[0][1]["env"]["AI_MEMORY_SERVER_URL"], env["AI_MEMORY_SERVER_URL"])

    def test_relative_socket_is_rejected(self):
        with self.assertRaisesRegex(PluginError, "HERDR_SOCKET_PATH 'elsewhere'.*absolute"):
            session_context("herdr", {"HERDR_SOCKET_PATH": "elsewhere"})

    def test_stable_names_distinguish_homonyms_and_follow_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / "first" / "repo", root / "second" / "repo"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            alias = root / "alias"
            alias.symlink_to(first, target_is_directory=True)
            self.assertEqual(automatic_session_name(first), automatic_session_name(alias))
            self.assertNotEqual(automatic_session_name(first), automatic_session_name(second))
            self.assertRegex(automatic_session_name(first), r"^ai-memory-repo-[a-f0-9]{16}$")
