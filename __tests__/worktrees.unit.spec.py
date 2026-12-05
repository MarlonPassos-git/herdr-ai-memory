import subprocess
import unittest
from pathlib import Path

from herdr_ai_memory.worktrees import validate_worktree_branch


class RecordingGitExecutor:
    def __init__(self, returncode):
        """Configure deterministic Git validation result."""
        self.returncode = returncode
        self.command = []

    def __call__(self, command, **_kwargs):
        """Record Git argv without touching a repository."""
        self.command = command
        return subprocess.CompletedProcess(command, self.returncode, "", "")


class WorktreeBranchTests(unittest.TestCase):
    def test_git_accepted_branch_returns_no_error(self):
        executor = RecordingGitExecutor(0)
        self.assertIsNone(validate_worktree_branch(Path("/repo"), "fix/login", executor))
        self.assertEqual(executor.command[-2:], ["--branch", "fix/login"])

    def test_invalid_branch_error_contains_value_and_expected_shape(self):
        error = validate_worktree_branch(Path("/repo"), "bad branch", RecordingGitExecutor(1))
        self.assertIn("'bad branch'", error)
        self.assertIn("git check-ref-format --branch", error)
