from pathlib import Path
import subprocess
import tempfile
import unittest

from herdr_ai_memory.worktrees import linked_worktree_roots, validate_worktree_branch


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

    def test_linked_roots_are_parsed_from_git_porcelain(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            linked = root / "aaa"
            linked.mkdir()
            output = f"worktree {root}\nHEAD 123\n\nworktree {linked}\nHEAD 456\n"
            executor = lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, output, "")
            self.assertEqual(linked_worktree_roots(root, executor),
                             (root.resolve(), linked.resolve()))
