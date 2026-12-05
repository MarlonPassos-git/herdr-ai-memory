import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.pane_readiness import require_idle_pane
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.scope import resolve_scope
from herdr_ai_memory.startup import StartupRestorer
from herdr_ai_memory.worktrees import discover_worktrees, git_checkout, require_checkout


def git(cwd, *arguments):
    return subprocess.run(
        ["git", "-C", str(cwd), *arguments], check=True, capture_output=True, text=True,
    ).stdout


def init_repo(path):
    path.mkdir(parents=True)
    git(path, "init", "-b", "main")
    git(path, "-c", "user.name=Test", "-c", "user.email=test@example.org",
        "commit", "--allow-empty", "-m", "Initial")


class WorktreeDiscoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "first" / "project"
        init_repo(self.repo)

    def test_lists_detached_and_branch_checkouts_alongside_primary(self):
        detached = self.root / "codex" / "café checkout"
        branch = self.root / "herdr" / "feature"
        missing = self.root / "missing"
        git(self.repo, "worktree", "add", "--detach", str(detached))
        git(self.repo, "worktree", "add", "-b", "fix/login", str(branch))
        git(self.repo, "worktree", "add", "--detach", str(missing))
        missing.rename(self.root / "moved")
        other = self.root / "second" / "project"
        init_repo(other)

        rows = {item.checkout.root: item for item in discover_worktrees(self.repo)}
        self.assertEqual(set(rows), {self.repo, detached, branch})
        self.assertIsNone(rows[detached].branch)
        self.assertEqual(rows[detached].commit, git(detached, "rev-parse", "HEAD").strip())
        self.assertEqual(rows[branch].branch, "fix/login")
        self.assertEqual(rows[branch].repository_root, self.repo)
        self.assertEqual(rows[branch].checkout.common_dir, self.repo / ".git")
        self.assertEqual([row.checkout.root for row in discover_worktrees(other)], [other])

    def test_repository_with_bare_primary_lists_only_usable_checkouts(self):
        bare = self.root / "bare.git"
        git(self.repo, "clone", "--bare", ".", str(bare))
        linked = self.root / "linked"
        git(bare, "worktree", "add", str(linked), "main")
        self.assertEqual([row.checkout.root for row in discover_worktrees(linked)], [linked])

    def test_revalidation_refuses_a_missing_checkout_or_foreign_repository_at_the_same_path(self):
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "--detach", str(linked))
        expected = git_checkout(linked)
        linked.rename(self.root / "moved")
        with self.assertRaisesRegex(PluginError, "unavailable; expected checkout"):
            require_checkout(linked, expected.repository_id)
        init_repo(linked)
        with self.assertRaisesRegex(PluginError, "found repository.*expected repository") as error:
            require_checkout(linked, expected.repository_id)
        self.assertIn(str(linked), str(error.exception))

    def test_revalidation_refuses_a_different_checkout_of_the_same_repository(self):
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "--detach", str(linked))
        repository_id = git_checkout(linked).repository_id
        with self.assertRaisesRegex(PluginError, f"found path {self.repo}; expected checkout {linked}"):
            require_checkout(linked, repository_id, observed=self.repo)

    def test_linked_checkout_uses_primary_project_marker_when_it_has_no_marker(self):
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "--detach", str(linked))
        (self.repo / ".ai-memory.toml").write_text('workspace = "team"\nproject = "memory"\n')
        scope = resolve_scope(linked, home=self.root)
        self.assertEqual((scope.checkout_root, scope.workspace, scope.project),
                         (linked, "team", "memory"))

    def test_restore_skips_replaced_worktree_before_touching_herdr_or_leases(self):
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "--detach", str(linked))
        registry = LaunchRegistry(self.root / "launches.json")
        registry.save(LaunchRecord("feature", "codex", "w1", "p1", str(linked),
                                   git_repository_id=git_checkout(linked).repository_id))
        linked.rename(self.root / "moved")
        init_repo(linked)
        herdr, api = Mock(), Mock()
        failures = StartupRestorer(herdr, Mock(), api, Mock(), registry).restore_all()
        self.assertEqual(len(failures), 1)
        self.assertIn(f"checkout {linked}: found repository", failures[0])
        self.assertIn("expected repository", failures[0])
        self.assertEqual(herdr.mock_calls, [])
        self.assertEqual(api.mock_calls, [])

    def test_idle_pane_with_stale_metadata_cannot_launch_in_wrong_checkout(self):
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "--detach", str(linked))
        herdr = Mock()
        # Simulate stale Herdr metadata while procfs reports the real shell CWD.
        herdr.list_panes.return_value = [{"pane_id": "p1", "cwd": str(linked)}]
        herdr.process_info.return_value = {
            "shell_pid": os.getpid(), "foreground_process_group_id": os.getpid(),
            "foreground_processes": [],
        }
        repository_id = git_checkout(linked).repository_id
        with self.assertRaisesRegex(PluginError, "found path .*expected checkout") as error:
            require_idle_pane(herdr, "w1", "p1", linked, repository_id=repository_id)
        self.assertIn(str(linked), str(error.exception))
