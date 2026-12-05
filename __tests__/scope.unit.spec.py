import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.scope import (
    find_nearest_marker,
    parse_marker_line,
    project_contains_workstream,
    read_marker_values,
    resolve_checkout_root,
    resolve_main_repo_root,
    resolve_project,
    resolve_scope,
)


class ScopeTests(unittest.TestCase):
    def test_nearest_marker_pins_workspace_and_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            child = root / "repo/subdir"
            child.mkdir(parents=True)
            (root / ".ai-memory.toml").write_text('workspace = "outer"\n')
            (root / "repo/.ai-memory.toml").write_text('workspace = "team"\nproject = "api"\n')
            scope = resolve_scope(child, root)
            self.assertEqual((scope.workspace, scope.project), ("team", "api"))

    def test_git_root_is_project_and_checkout_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "sample-repo"
            child = root / "src"
            child.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            scope = resolve_scope(child, Path(directory))
            self.assertEqual(scope.project, "sample-repo")
            self.assertEqual(scope.checkout_root, root.resolve())

    def test_non_git_checkout_is_exact_canonical_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory).resolve()
            self.assertEqual(resolve_checkout_root(cwd), cwd)

    def test_linked_worktree_uses_main_project_and_distinct_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            main = Path(directory) / "main-project"
            linked = Path(directory) / "feature-checkout"
            main.mkdir()
            subprocess.run(["git", "init", "-q", str(main)], check=True)
            subprocess.run(["git", "-C", str(main), "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-qm", "init"], check=True)
            subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(linked), "-b", "feature"], check=True)
            scope = resolve_scope(linked, Path(directory))
            self.assertEqual(scope.project, "main-project")
            self.assertEqual(scope.checkout_root, linked.resolve())
            self.assertEqual(resolve_main_repo_root(linked, linked), main.resolve())

    def test_marker_walk_and_line_parser_are_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            child = root / "child"
            child.mkdir()
            marker = root / ".ai-memory.toml"
            marker.write_text('project_strategy = "repo-root"\n')
            self.assertEqual(find_nearest_marker(child, root, child), marker)
            self.assertEqual(parse_marker_line(' project = "api"', "project"), "api")
            self.assertIsNone(parse_marker_line("project = api", "project"))
            self.assertEqual(read_marker_values(marker)["project_strategy"], "repo-root")

    def test_project_resolution_honors_all_strategies(self):
        cwd = Path("/tmp/repo/subdir")
        root = Path("/tmp/repo")
        self.assertEqual(resolve_project({"project": "pinned"}, cwd, root), "pinned")
        self.assertEqual(resolve_project({"workspace": "team"}, cwd, root), "subdir")
        self.assertEqual(resolve_project({"project_strategy": "repo_root"}, cwd, root), "repo")


class ProjectAliasTests(unittest.TestCase):
    def test_project_listing_requires_exact_workstream_id_not_only_name(self):
        for identifier, expected in (("expected-id", True), ("other-id", False)):
            with self.subTest(identifier=identifier):
                runner = Mock(return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps([{"name": "feature", "workstream_id": identifier}]), "",
                ))
                self.assertEqual(project_contains_workstream(
                    "app", "team", "expected-id", Path("/repo"), runner,
                ), expected)
                self.assertEqual(runner.call_args.args[0], [
                    "ai-memory", "workstreams", "--workspace", "team", "--project", "app",
                    "--limit", "100", "--json",
                ])
                self.assertEqual(runner.call_args.kwargs["cwd"], Path("/repo"))

    def test_invalid_or_failed_listing_does_not_certify_project(self):
        for stdout, status in (("invalid", 0), ("{}", 0), ('["invalid"]', 0), ("[]", 1)):
            with self.subTest(stdout=stdout, status=status):
                runner = Mock(return_value=subprocess.CompletedProcess([], status, stdout, ""))
                with self.assertRaisesRegex(PluginError, "project scope"):
                    project_contains_workstream("app", "team", "id", Path("/repo"), runner)

    def test_timeout_does_not_certify_project(self):
        runner = Mock(side_effect=subprocess.TimeoutExpired("ai-memory", 10))
        with self.assertRaisesRegex(PluginError, "project scope"):
            project_contains_workstream("app", "team", "id", Path("/repo"), runner)
