from pathlib import Path
import subprocess
import tempfile
import unittest

from herdr_ai_memory.scope import (
    find_nearest_marker, parse_marker_line, read_marker_values, resolve_checkout_root,
    resolve_project, resolve_scope,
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

