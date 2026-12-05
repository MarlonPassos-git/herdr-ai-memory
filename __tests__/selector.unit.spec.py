import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.models import Workstream
from herdr_ai_memory.selector import (
    WorkstreamSelector,
    agent_fzf_arguments,
    fzf_arguments,
    render_rows,
    validate_new_name,
)
from herdr_ai_memory.worktrees import GitCheckout, GitWorktree


class QueueExecutor:
    def __init__(self, outputs):
        """Seed deterministic fzf responses."""

        self.outputs = iter(outputs)
        self.calls = []

    def __call__(self, *args, **kwargs):
        """Return next simulated subprocess response."""

        self.calls.append((args, kwargs))
        response = next(self.outputs)
        returncode, output = response if isinstance(response, tuple) else (0, response)
        return subprocess.CompletedProcess(args[0], returncode, output, "")


class SelectorTests(unittest.TestCase):
    def test_name_validation_rejects_shape_and_duplicate(self):
        self.assertIn("expected", validate_new_name("Bad name", lambda _: False))
        self.assertIn("duplicate", validate_new_name("feature", lambda _: True))
        self.assertIsNone(validate_new_name("feature-1", lambda _: False))

    def test_rows_dim_active_and_show_empty_notice(self):
        active = Workstream("feature", "codex", 1_000_000, True)
        self.assertIn("[in use]", render_rows([active])[1])
        self.assertIn("No workstream", render_rows([])[1])

    def test_linked_workstream_selection_preserves_checkout_destination(self):
        checkout = Path("/repo-worktrees/aaa")
        row = Workstream("aaa", "codex", 1_000_000, False, checkout_root=checkout)
        selected = WorkstreamSelector(QueueExecutor(["enter\naaa\tAAA\n"])).choose(
            [row], lambda _: False,
        )
        self.assertEqual(selected.checkout_root, checkout)
        self.assertIn("[aaa]", render_rows([row])[1])

    def test_detached_worktree_can_be_opened_without_any_workstreams(self):
        root = Path("/codex/café checkout")
        repo = Path("/projects/example")
        worktree = GitWorktree(GitCheckout(root, repo / ".git", "repository"),
                               None, "123456789abc123456789abc", repo)
        executor = QueueExecutor(["x\n__worktree_0\tOpen\n", "enter\n__worktree_0\tOpen\n"])
        selected = WorkstreamSelector(executor).choose([], lambda _: False, existing_worktrees=(worktree,))
        self.assertEqual((selected.action, selected.checkout_root), ("open_worktree", root))
        picker_input = executor.calls[0][1]["input"]
        for label in ("Open existing worktree", "detached 123456789abc", str(root), str(repo)):
            self.assertIn(label, picker_input)

    def test_resume_cancel_and_new_retry_flows(self):
        row = Workstream("feature", "codex", 1_000_000, False)
        resume = WorkstreamSelector(QueueExecutor(["enter\nfeature\tFeature\n"])).choose([row], lambda _: False)
        cancel = WorkstreamSelector(QueueExecutor(["q\nfeature\tFeature\n"])).choose([row], lambda _: False)
        names = iter(["Bad name", "new-one"])
        create = WorkstreamSelector(QueueExecutor(["n\n__new__\t+ New\n"]), lambda _: next(names)).choose([], lambda _: False)
        self.assertEqual((resume.action, resume.workstream_name, resume.fresh),
                         ("resume", "feature", True))
        self.assertEqual(cancel.action, "cancel")
        self.assertEqual((create.action, create.workstream_name), ("new", "new-one"))

    def test_new_workstream_interrupt_or_eof_cancels_without_validating_name(self):
        for error in (KeyboardInterrupt, EOFError):
            with self.subTest(error=error):
                duplicate_check = Mock()
                selector = WorkstreamSelector(
                    QueueExecutor(["n\n__new__\t+ New\n"]),
                    input_reader=Mock(side_effect=error),
                )
                self.assertEqual(selector.choose([], duplicate_check).action, "cancel")
                duplicate_check.assert_not_called()

    def test_worktree_branch_interrupt_cancels_creation(self):
        validator = Mock()
        selector = WorkstreamSelector(
            QueueExecutor(["w\n__new__\t+ New\n", "n\n__new__\t+ New\n"]),
            input_reader=Mock(side_effect=["new-one", KeyboardInterrupt]),
            branch_validator=validator,
        )
        self.assertEqual(selector.choose([], lambda _: False).action, "cancel")
        validator.assert_not_called()

    def test_f_toggles_default_fresh_mode_off_for_existing_workstream(self):
        row = Workstream("feature", "codex", 1_000_000, False)
        executor = QueueExecutor(["f\nfeature\tFeature\n", "enter\nfeature\tFeature\n"])
        selected = WorkstreamSelector(executor).choose([row], lambda _: False)
        self.assertEqual((selected.action, selected.workstream_name, selected.fresh),
                         ("resume", "feature", False))

    def test_agent_key_selects_harness_for_resume(self):
        row = Workstream("feature", "codex", 1_000_000, False)
        executor = QueueExecutor([
            "a\nfeature\tFeature\n", "claude\tClaude Code\n", "enter\nfeature\tFeature\n",
        ])
        selector = WorkstreamSelector(executor, agents=("codex", "claude"))
        selected = selector.choose([row], lambda _: False)
        self.assertEqual((selected.action, selected.agent), ("resume", "claude"))

    def test_cancelled_agent_picker_preserves_fresh_and_row(self):
        row = Workstream("feature", "codex", 1_000_000, False)
        executor = QueueExecutor([
            "f\nfeature\tFeature\n", "a\nfeature\tFeature\n", (130, ""),
            "enter\nfeature\tFeature\n",
        ])
        selector = WorkstreamSelector(executor, agents=("codex", "claude"))
        selected = selector.choose([row], lambda _: False)
        self.assertEqual((selected.fresh, selected.agent), (False, "codex"))
        self.assertIn("start:pos(2)", " ".join(executor.calls[-1][0][0]))

    def test_fresh_toggle_is_ignored_for_new_workstream(self):
        executor = QueueExecutor(["f\n__new__\t+ New\n", "n\n__new__\t+ New\n"])
        selected = WorkstreamSelector(executor, lambda _: "new-one").choose([], lambda _: False)
        self.assertEqual((selected.action, selected.workstream_name, selected.fresh),
                         ("new", "new-one", False))

    def test_worktree_toggle_uses_workstream_name_as_default_branch(self):
        answers = iter(["new-one", ""])
        executor = QueueExecutor(["w\n__new__\t+ New\n", "n\n__new__\t+ New\n"])
        selected = WorkstreamSelector(executor, lambda _: next(answers)).choose([], lambda _: False)
        self.assertEqual((selected.workstream_name, selected.worktree_branch),
                         ("new-one", "new-one"))

    def test_worktree_name_may_match_workstream_from_source_checkout(self):
        answers = iter(["feature", ""])
        executor = QueueExecutor(["w\n__new__\t+ New\n", "n\n__new__\t+ New\n"])
        selected = WorkstreamSelector(executor, lambda _: next(answers)).choose(
            [], lambda name: name == "feature",
        )
        self.assertEqual((selected.workstream_name, selected.worktree_branch),
                         ("feature", "feature"))

    def test_worktree_branch_can_be_edited_and_retries_invalid_value(self):
        answers = iter(["new-one", "bad branch", "fix/new-one"])

        def errors(branch):
            return "invalid branch" if " " in branch else None

        executor = QueueExecutor(["w\n__new__\t+ New\n", "n\n__new__\t+ New\n"])
        with patch("builtins.print") as printer:
            selected = WorkstreamSelector(
                executor, lambda _: next(answers), branch_validator=errors,
            ).choose([], lambda _: False)
        self.assertEqual(selected.worktree_branch, "fix/new-one")
        printer.assert_called_once_with("invalid branch")

    def test_worktree_mode_does_not_move_existing_workstream(self):
        row = Workstream("feature", "codex", 1_000_000, False)
        executor = QueueExecutor([
            "w\nfeature\tFeature\n", "enter\nfeature\tFeature\n",
            "w\nfeature\tFeature\n", "enter\nfeature\tFeature\n",
        ])
        selected = WorkstreamSelector(executor).choose([row], lambda _: False)
        self.assertEqual((selected.action, selected.worktree_branch), ("resume", None))

    def test_active_and_empty_rows_cannot_be_opened(self):
        active = Workstream("busy", "codex", 1_000_000, True)
        executor = QueueExecutor(["f\nbusy\tBusy\n", "enter\nbusy\tBusy\n",
                                  "enter\n__empty__\tEmpty\n", "enter\n__new__\t+ New\n"])
        selected = WorkstreamSelector(executor, lambda _: "fresh").choose([active], lambda _: False)
        self.assertEqual(selected.action, "new")

    def test_default_fresh_restarts_active_row_after_confirmation(self):
        active = Workstream("busy", "codex", 1_000_000, True)
        prompts = []
        selector = WorkstreamSelector(
            QueueExecutor(["enter\nbusy\tBusy\n"]),
            confirm_reader=lambda prompt: prompts.append(prompt) or "y",
        )
        selected = selector.choose([active], lambda _: False)
        self.assertEqual((selected.action, selected.workstream_name, selected.fresh),
                         ("restart_fresh", "busy", True))
        self.assertIn("sync", prompts[0])

    def test_active_fresh_can_switch_to_another_agent(self):
        active = Workstream("busy", "codex", 1_000_000, True)
        executor = QueueExecutor([
            "a\nbusy\tBusy\n", "claude\tClaude Code\n", "enter\nbusy\tBusy\n",
        ])
        prompts = []
        selector = WorkstreamSelector(
            executor, confirm_reader=lambda prompt: prompts.append(prompt) or "y",
            agents=("codex", "claude"),
        )
        selected = selector.choose([active], lambda _: False)
        self.assertEqual((selected.action, selected.agent), ("restart_fresh", "claude"))
        self.assertIn("Codex", prompts[0])
        self.assertIn("Claude Code Fresh", prompts[0])

    def test_active_row_requires_confirmation_before_termination(self):
        active = Workstream("busy", "codex", 1_000_000, True)
        prompts = []
        answers = iter(["n", "y"])
        executor = QueueExecutor(["x\nbusy\tBusy\n", "x\nbusy\tBusy\n"])
        selector = WorkstreamSelector(
            executor, confirm_reader=lambda prompt: prompts.append(prompt) or next(answers),
        )
        selected = selector.choose([active], lambda _: False)
        self.assertEqual(selected, type(selected)("terminate", "busy"))
        self.assertEqual(len(prompts), 2)
        self.assertIn("busy", prompts[0])
        self.assertIn("Codex", prompts[0])

    def test_lifecycle_keys_do_not_open_inactive_row(self):
        inactive = Workstream("ready", "codex", 1_000_000, False)
        executor = QueueExecutor(["x\nready\tReady\n", "enter\nready\tReady\n"])
        selected = WorkstreamSelector(executor).choose([inactive], lambda _: False)
        self.assertEqual((selected.action, selected.workstream_name), ("resume", "ready"))

    def test_fzf_contract_has_normal_and_search_modes(self):
        arguments = " ".join(fzf_arguments(False))
        self.assertIn("--disabled", arguments)
        self.assertIn("enable-search", arguments)
        self.assertIn("disable-search", arguments)
        self.assertIn("--expect=enter,l,f,w,x,a,n,h,q", arguments)
        self.assertIn("Agent: Codex", arguments)
        self.assertIn("unbind(j,k,l,f,w,x,a,h,q,n,/)", arguments)
        self.assertIn("x terminates", arguments)
        self.assertNotIn("terminates+closes", arguments)
        self.assertIn("Fresh: OFF", arguments)
        self.assertIn("Fresh: ON", " ".join(fzf_arguments()))
        self.assertIn("Worktree: ON", " ".join(fzf_arguments(worktree=True)))
        self.assertIn("start:pos(2)", " ".join(fzf_arguments(True, 2)))
        self.assertIn("--prompt=Agent>", " ".join(agent_fzf_arguments(2)))
        self.assertIn("start:pos(2)", " ".join(agent_fzf_arguments(2)))

    def test_switch_mode_resumes_existing_session_by_default(self):
        row = Workstream("next", "codex", 1_000_000, False)
        selected = WorkstreamSelector(
            QueueExecutor(["enter\nnext\tNext\n"]), switch_mode=True,
        ).choose([row], lambda _: False)
        self.assertEqual((selected.action, selected.workstream_name, selected.fresh),
                         ("resume", "next", False))

    def test_switch_mode_cannot_terminate_active_destination_or_create_worktree(self):
        row = Workstream("busy", "codex", 1_000_000, True)
        executor = QueueExecutor([
            "w\nbusy\tBusy\n", "x\nbusy\tBusy\n", "f\nbusy\tBusy\n",
            "enter\nbusy\tBusy\n", "n\n__new__\t+ New\n",
        ])
        reader = Mock()
        selected = WorkstreamSelector(
            executor, lambda _: "new-task", confirm_reader=reader, switch_mode=True,
        ).choose([row], lambda _: False)
        self.assertEqual((selected.action, selected.worktree_branch), ("new", None))
        reader.assert_not_called()

    def test_switch_mode_controls_describe_same_pane_without_lifecycle_keys(self):
        arguments = " ".join(fzf_arguments(False, switch_mode=True))
        self.assertIn("Same pane", arguments)
        self.assertIn("--expect=enter,l,f,a,n,h,q", arguments)
        self.assertIn("enable-search", arguments)
        self.assertIn("disable-search", arguments)
        self.assertNotIn("w toggles", arguments)
        self.assertNotIn("x terminates", arguments)
