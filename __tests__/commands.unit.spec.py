import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from herdr_ai_memory.agents import HARNESS_EXECUTABLES
from herdr_ai_memory.commands import HerdrClient, LayoutBuilder, build_agent_command
from herdr_ai_memory.errors import PluginError


class JsonExecutor:
    def __init__(self, responses):
        """Seed deterministic Herdr JSON responses."""
        self.responses = iter(responses)
        self.commands = []

    def __call__(self, command, **kwargs):
        """Record argv and return next response."""
        self.commands.append(command)
        return next(self.responses)


class RecordingClient:
    def __init__(self, fail_at=None):
        """Configure optional simulated mutation failure."""
        self.events = []
        self.fail_at = fail_at

    def split(self, pane, direction, ratio, cwd):
        """Record split and return predictable pane ID."""
        self.events.append(("split", pane, direction, ratio, cwd))
        return f"{direction}-pane"

    def rename_tab(self, tab, label):
        self.events.append(("rename", tab, label))
        if self.fail_at == "rename":
            raise PluginError("rename failed")

    def run(self, pane, command):
        self.events.append(("run", pane, command))
        if self.fail_at == "agent" and command == "agent":
            raise PluginError("agent response failed")
        if self.fail_at == "editor" and command.endswith("&& nvim ."):
            raise PluginError("editor failed")

    def close(self, pane):
        """Record rollback close."""

        self.events.append(("close", pane))


class CommandTests(unittest.TestCase):
    def test_project_uuid_replaces_name_for_every_harness_and_launch_mode(self):
        identifier = "00000000-0000-0000-0000-000000000003"
        for agent in HARNESS_EXECUTABLES:
            for action, fresh in (("new", False), ("resume", False), ("resume", True)):
                with self.subTest(agent=agent, action=action, fresh=fresh):
                    argv = shlex.split(build_agent_command(action, "shared", agent, fresh,
                                                            "default", "widget", identifier))
                    self.assertIn("--project-id=" + identifier, argv)
                    self.assertNotIn("--project", argv)
                    self.assertEqual(argv[-1], agent)
                    self.assertEqual("--fresh" in argv, fresh)

    def test_only_linked_codex_launches_disable_the_shared_daemon(self):
        for action in ("new", "resume"):
            with self.subTest(action=action):
                codex = shlex.split(build_agent_command(action, "feature", "codex", linked_worktree=True))
                claude = shlex.split(build_agent_command(action, "feature", "claude", linked_worktree=True))
                self.assertEqual(codex[-2:], ["codex", "--no-daemon"])
                self.assertEqual(claude[-1], "claude")
                self.assertNotIn("--no-daemon", claude)

    def test_new_codex_launch_uses_default_daemon_behavior(self):
        command = build_agent_command("new", "feature-1", "codex")
        self.assertEqual(command, "env HERDR_AGENT=codex ai-memory run --require-server --executable codex --new feature-1 codex")

    def test_fresh_codex_resume_uses_default_daemon_behavior(self):
        """Fresh mode starts a new native session in the same workstream."""
        command = build_agent_command("resume", "feature-1", "codex", fresh=True)
        self.assertEqual(command, "env HERDR_AGENT=codex ai-memory run --require-server --executable codex --workstream feature-1 --fresh codex")

    def test_codex_resume_preserves_workstream_name_and_default_daemon_behavior(self):
        name = "feature; echo unexpected"
        command = build_agent_command("resume", name, "codex")
        self.assertEqual(shlex.split(command), [
            "env", "HERDR_AGENT=codex", "ai-memory", "run",
            "--require-server", "--executable", "codex",
            "--workstream", name, "codex",
        ])

    def test_other_harnesses_receive_no_codex_arguments(self):
        for agent in ("claude", "opencode", "grok"):
            with self.subTest(agent=agent):
                command = build_agent_command("resume", "feature", agent)
                self.assertEqual(shlex.split(command), [
                    "env", f"HERDR_AGENT={agent}", "ai-memory", "run",
                    "--require-server", "--executable", HARNESS_EXECUTABLES[agent],
                    "--workstream", "feature", agent,
                ])

    def test_fresh_restart_preserves_ai_memory_scope(self):
        command = build_agent_command("resume", "default", "codex", fresh=True,
                                      workspace="eengs-6426", project="herdr-ai-memory")
        self.assertEqual(
            command,
            "env HERDR_AGENT=codex ai-memory run --require-server --executable codex --workspace eengs-6426 "
            "--project herdr-ai-memory --workstream default --fresh codex",
        )

    def test_all_launch_modes_set_executable_before_harness_to_skip_exit_menu(self):
        for agent, executable in HARNESS_EXECUTABLES.items():
            for action, fresh in (("new", False), ("resume", False), ("resume", True)):
                with self.subTest(agent=agent, action=action, fresh=fresh):
                    argv = shlex.split(build_agent_command(action, "feature", agent, fresh))
                    self.assertEqual(argv[4:7], ["--require-server", "--executable", executable])
                    self.assertLess(argv.index("--executable"), len(argv) - 1)
                    self.assertNotIn("--no-daemon", argv)

    def test_herdr_client_parses_split_and_builds_argv(self):
        response = subprocess.CompletedProcess([], 0, '{"result":{"pane":{"pane_id":"p2"}}}', "")
        executor = JsonExecutor([response])
        pane = HerdrClient("herdr", executor).split("p1", "down", 0.15, Path("/repo"))
        self.assertEqual(pane, "p2")
        self.assertEqual(executor.commands[0][:4], ["herdr", "pane", "split", "p1"])

    def test_plain_pane_command_accepts_empty_success_output(self):
        response = subprocess.CompletedProcess([], 0, "", "")
        executor = JsonExecutor([response])
        HerdrClient("herdr", executor).run("editor", "nvim .")
        self.assertEqual(executor.commands[0], ["herdr", "pane", "run", "editor", "nvim ."])

    def test_workspace_close_targets_only_explicit_workspace(self):
        response = subprocess.CompletedProcess([], 0, '{"result":{}}', "")
        executor = JsonExecutor([response])
        HerdrClient("herdr", executor).close_workspace("w1")
        self.assertEqual(executor.commands[0], ["herdr", "workspace", "close", "w1"])

    def test_worktree_source_prefers_the_grouped_parent(self):
        repo = Path("/projects/repo")
        membership = {"repo_root": str(repo), "checkout_path": str(repo), "is_linked_worktree": False}
        response = {"result": {"workspaces": [
            {"workspace_id": "duplicate", "label": "repo"},
            {"workspace_id": "child", "worktree": {**membership, "is_linked_worktree": True}},
            {"workspace_id": "other-parent", "worktree": {
                **membership, "repo_root": "/other/repo", "checkout_path": "/other/repo",
            }},
            {"workspace_id": "parent", "worktree": membership},
        ]}}
        executor = JsonExecutor([subprocess.CompletedProcess([], 0, json.dumps(response), "")])
        self.assertEqual(HerdrClient("herdr", executor).worktree_source(repo), "parent")

    def test_worktree_open_uses_the_primary_directory_without_a_grouped_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            repo = Path("/projects/repo")
            listed = {"result": {"workspaces": [{"workspace_id": "shell"}]}}
            opened = {"result": {
                "workspace": {"workspace_id": "w2"}, "tab": {"tab_id": "t1"},
                "root_pane": {"pane_id": "p1"}, "worktree": {"path": directory},
            }}
            executor = JsonExecutor([subprocess.CompletedProcess([], 0, json.dumps(payload), "")
                                     for payload in (listed, opened)])
            client = HerdrClient("herdr", executor)
            client.open_worktree(client.worktree_source(repo), target)
        self.assertEqual(executor.commands[1], [
            "herdr", "worktree", "open", "--cwd", str(repo),
            "--path", directory, "--no-focus",
        ])

    def test_worktree_creation_returns_launch_topology_without_focusing(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = {"result": {
                "workspace": {"workspace_id": "w2"}, "tab": {"tab_id": "w2:t1"},
                "root_pane": {"pane_id": "w2:p1"}, "worktree": {"path": directory},
            }}
            response = subprocess.CompletedProcess([], 0, json.dumps(payload), "")
            executor = JsonExecutor([response])
            target = HerdrClient("herdr", executor).create_worktree("w1", "fix/login")
        self.assertEqual((target.workspace_id, target.root_pane_id), ("w2", "w2:p1"))
        self.assertEqual(executor.commands[0], [
            "herdr", "worktree", "create", "--workspace", "w1",
            "--branch", "fix/login", "--no-focus",
        ])

    def test_workspace_focus_targets_created_worktree(self):
        response = subprocess.CompletedProcess([], 0, '{"result":{}}', "")
        executor = JsonExecutor([response])
        HerdrClient("herdr", executor).focus_workspace("w2")
        self.assertEqual(executor.commands[0], ["herdr", "workspace", "focus", "w2"])

    def test_existing_worktree_open_returns_launch_topology(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = {"result": {
                "workspace": {"workspace_id": "w2"}, "tab": {"tab_id": "w2:t1"},
                "root_pane": {"pane_id": "w2:p1"}, "worktree": {"path": directory},
            }}
            executor = JsonExecutor([subprocess.CompletedProcess([], 0, json.dumps(payload), "")])
            HerdrClient("herdr", executor).open_worktree("w1", Path(directory))
        self.assertEqual(executor.commands[0], [
            "herdr", "worktree", "open", "--workspace", "w1",
            "--path", directory, "--no-focus",
        ])

    def test_worktree_creation_rejects_incomplete_response(self):
        response = subprocess.CompletedProcess([], 0, '{"result":{"workspace":{}}}', "")
        client = HerdrClient("herdr", JsonExecutor([response]))
        with self.assertRaisesRegex(PluginError, "root_pane.pane_id"):
            client.create_worktree("w1", "fix")

    def test_global_pane_list_uses_official_unscoped_command(self):
        response = subprocess.CompletedProcess([], 0, '{"result":{"panes":[{"pane_id":"w2:p2"}]}}', "")
        executor = JsonExecutor([response])
        panes = HerdrClient("herdr", executor).list_all_panes()
        self.assertEqual((panes, executor.commands[0]),
                         ([{"pane_id": "w2:p2"}], ["herdr", "pane", "list"]))

    def test_neighbor_accepts_compact_response(self):
        response = subprocess.CompletedProcess(
            [], 0, '{"result":{"neighbor":{"pane_id":"w1:p1"}}}', "",
        )
        executor = JsonExecutor([response])

        pane_id = HerdrClient("herdr", executor).neighbor("w1:p3", "left")

        self.assertEqual(pane_id, "w1:p1")
        self.assertEqual(
            executor.commands[0],
            ["herdr", "pane", "neighbor", "--pane", "w1:p3", "--direction", "left"],
        )

    def test_neighbor_returns_destination_instead_of_source_from_official_response(self):
        payload = {"result": {"neighbor": {
            "pane_id": "w1:p3", "neighbor_pane_id": "w1:p1", "direction": "left",
        }}}
        response = subprocess.CompletedProcess([], 0, json.dumps(payload), "")
        self.assertEqual(HerdrClient("herdr", JsonExecutor([response])).neighbor("w1:p3", "left"),
                         "w1:p1")

    def test_absent_neighbor_never_falls_back_to_source_pane(self):
        payload = {"result": {"neighbor": {
            "pane_id": "w1:p3", "neighbor_pane_id": None, "direction": "left",
        }}}
        response = subprocess.CompletedProcess([], 0, json.dumps(payload), "")
        client = HerdrClient("herdr", JsonExecutor([response]))
        with self.assertRaisesRegex(PluginError, "expected adjacent pane id"):
            client.neighbor("w1:p3", "left")

    def test_herdr_client_reports_failed_and_malformed_commands(self):
        failed = subprocess.CompletedProcess([], 1, "", "bad")
        malformed = subprocess.CompletedProcess([], 0, "not json", "")
        client = HerdrClient("herdr", JsonExecutor([failed]))
        with self.assertRaisesRegex(PluginError, "failed"):
            client.close("p1")
        client = HerdrClient("herdr", JsonExecutor([malformed]))
        with self.assertRaisesRegex(PluginError, "expected JSON"):
            client.close("p1")

    def test_layout_matches_hdl_and_preserves_source_focus(self):
        client = RecordingClient()
        LayoutBuilder(client).apply("source", "tab", Path("/repo"), "agent command")
        self.assertEqual(client.events[0][2:4], ("down", 0.85))
        self.assertEqual(client.events[1][2:4], ("right", 0.70))
        self.assertIn(("run", "right-pane", "agent command"), client.events)
        self.assertEqual(client.events[-1], ("run", "source", "cd /repo && nvim ."))

    def test_editor_changes_to_the_canonical_checkout_with_shell_quoting(self):
        client = RecordingClient()
        checkout = Path("/repo with spaces/$(unexpected)")
        LayoutBuilder(client).apply("source", "tab", checkout, "agent")
        self.assertEqual(shlex.split(client.events[-1][2]),
                         ["cd", str(checkout), "&&", "nvim", "."])

    def test_failure_before_process_rolls_back_reverse_order(self):
        client = RecordingClient("rename")
        layout = LayoutBuilder(client)
        checkout = Path("/repo")
        with self.assertRaises(PluginError):
            layout.apply("source", "tab", checkout, "agent")
        self.assertEqual(client.events[-2:], [("close", "right-pane"), ("close", "down-pane")])

    def test_failure_after_agent_start_preserves_created_panes(self):
        client = RecordingClient("editor")
        recorded = []
        layout = LayoutBuilder(client)
        checkout = Path("/repo")
        with self.assertRaises(PluginError):
            layout.apply("source", "tab", checkout, "agent", recorded.append)
        self.assertNotIn("close", [event[0] for event in client.events])
        self.assertEqual(recorded, ["right-pane"])

    def test_uncertain_agent_submission_never_rolls_back_panes(self):
        client = RecordingClient("agent")
        layout = LayoutBuilder(client)
        checkout = Path("/repo")
        with self.assertRaises(PluginError):
            layout.apply("source", "tab", checkout, "agent")
        self.assertNotIn("close", [event[0] for event in client.events])
