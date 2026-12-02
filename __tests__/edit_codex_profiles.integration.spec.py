from pathlib import Path
from dataclasses import replace
from itertools import chain, repeat
import shlex
import tempfile
import unittest
from unittest.mock import Mock, patch

from herdr_ai_memory.codex_profiles import prepare_profiles
from herdr_ai_memory.commands import HerdrClient
from herdr_ai_memory.edit_codex_profiles import edit_codex_profiles
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import ActiveRunIdentity, CodexProfiles, PluginConfig, Workstream
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.sessions import HerdrSession

NATIVE_ID = "12345678-1234-1234-1234-123456789abc"


class EditCodexProfilesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.checkout = Path(temporary.name)
        self.home = self.checkout / "codex home"
        self.home.mkdir()
        (self.home / "front.config.toml").write_text('model = "fixture"')
        self.profiles = prepare_profiles(self.home, ("front",))
        self.session = HerdrSession("main", "/tmp/edit-profiles-test.sock")
        self.registry = LaunchRegistry(self.checkout / "launches.json", self.session)
        self.record = LaunchRecord("feature", "codex", "w1", "p1", str(self.checkout),
                                   "default", "example", herdr_session=self.session.socket_path)
        self.registry.save(self.record)
        self.environment = {
            "CODEX_HOME": str(self.home),
            "HERDR_PLUGIN_CONFIG_DIR": str(self.checkout),
            "HERDR_AI_MEMORY_SOURCE_WORKSPACE": "w1", "HERDR_AI_MEMORY_SOURCE_TAB": "t1",
            "HERDR_AI_MEMORY_SOURCE_PANE": "p1", "HERDR_AI_MEMORY_SOURCE_CWD": str(self.checkout),
        }
        self.chooser = Mock(return_value=self.profiles)
        self.reader = Mock(return_value="y")
        self.reporter, self.waiter = Mock(), Mock()
        self.client = Mock(spec=HerdrClient)
        self.client.list_panes.return_value = [{"pane_id": "p1", "cwd": str(self.checkout)}]
        self.client.process_info.return_value = {
            "shell_pid": 101, "foreground_process_group_id": 101, "foreground_processes": [],
        }
        self.repository = Mock()
        self.repository.active_for_checkout.return_value = []
        self.repository.list_for.return_value = [Workstream("feature", None, 1, False)]
        self.terminator = Mock()
        self.terminator.certify_live.return_value = self.record
        self.finalize = Mock(return_value=self.record)
        self.verify_started = Mock()
        self.validate = Mock()
        boundaries = (
            patch.multiple("herdr_ai_memory.edit_codex_profiles",
                           _registry=Mock(return_value=self.registry),
                           load_config=Mock(return_value=PluginConfig(self.checkout / "memory.sqlite")),
                           require_database=Mock(), require_executables=Mock(),
                           WorkstreamRepository=Mock(return_value=self.repository),
                           HerdrClient=Mock(return_value=self.client),
                           RunTerminator=Mock(return_value=self.terminator),
                           AiMemoryRunClient=Mock(),
                           validate_profiles=self.validate, finalize_active_run=self.finalize,
                           _verify_started=self.verify_started),
            patch("herdr_ai_memory.pane_actions.HerdrClient", return_value=self.client),
            patch("herdr_ai_memory.pane_actions.selectable_workstreams", return_value={"feature"}),
        )
        for boundary in boundaries:
            boundary.start()
            self.addCleanup(boundary.stop)

    def edit(self):
        return edit_codex_profiles(self.environment, chooser=self.chooser, reader=self.reader,
                                   reporter=self.reporter, waiter=self.waiter)

    def active_session(self):
        identity = ActiveRunIdentity("run", "workstream", "codex", "host:3", self.checkout,
                                     "repo", "tree", NATIVE_ID)
        self.repository.active_for_checkout.return_value = [
            Workstream("feature", "codex", 1, True, identity),
        ]
        rollouts = self.home / "sessions" / "2026" / "11" / "30"
        rollouts.mkdir(parents=True)
        (rollouts / f"rollout-2026-11-30T00-00-00-{NATIVE_ID}.jsonl").write_text(
            '{"type":"session_meta","payload":{"id":"' + NATIVE_ID
            + '","cwd":"' + str(self.checkout) + '"}}\n',
        )

    def test_first_start_of_recorded_idle_pane_applies_selection_without_confirmation(self):
        self.assertEqual(self.edit(), 0)
        self.reader.assert_not_called()
        self.finalize.assert_not_called()
        pane, command = self.client.run.call_args.args
        self.assertEqual((pane, shlex.split(command)[-2:]), ("p1", ["-p", "front"]))
        self.assertEqual(self.registry.all()[0].codex_profiles, self.profiles)
        self.client.report_workstream.assert_called_once_with("p1", "feature", profiles=self.profiles)

    def test_idle_launch_waits_for_the_same_shell_to_finish_starting(self):
        busy = {"shell_pid": 101, "foreground_process_group_id": 102,
                "foreground_processes": [{"pid": 102, "name": "git"}]}
        idle = self.client.process_info.return_value
        self.client.process_info.side_effect = chain((busy, busy), repeat(idle))

        with patch("herdr_ai_memory.pane_readiness.time.sleep"):
            self.assertEqual(self.edit(), 0)

        self.assertEqual(self.registry.all()[0].codex_profiles, self.profiles)
        self.reader.assert_not_called()
        self.finalize.assert_not_called()

    def test_busy_pane_without_active_lease_explains_how_to_continue(self):
        self.client.process_info.return_value = {
            "shell_pid": 101, "foreground_process_group_id": 102,
            "foreground_processes": [{"pid": 102, "name": "codex"}],
        }

        with patch("herdr_ai_memory.pane_readiness.time.sleep"):
            self.assertEqual(self.edit(), 1)

        self.assertIn("no active AI Memory lease", self.reporter.call_args.args[0])
        self.assertIn("Exit the foreground program", self.reporter.call_args.args[0])
        self.chooser.assert_not_called()
        self.finalize.assert_not_called()
        self.client.run.assert_not_called()
        self.assertEqual(self.registry.all(), [self.record])

    def test_active_edit_requires_confirmation_and_pins_native_resume(self):
        self.active_session()
        self.assertEqual(self.edit(), 0)
        self.finalize.assert_called_once()
        self.reader.assert_called_once()
        argv = shlex.split(self.client.run.call_args.args[1])
        self.assertEqual(argv[-5:], ["codex", "resume", NATIVE_ID, "-p", "front"])
        self.assertEqual(self.registry.all()[0].codex_resume_id, NATIVE_ID)

    def test_active_legacy_profile_is_preselected_and_keeping_it_leaves_the_run_open(self):
        self.active_session()
        self.terminator.certify_live.return_value = replace(self.record, codex_profiles=self.profiles)
        self.assertEqual(self.edit(), 0)
        self.chooser.assert_called_once_with(self.home, self.checkout, self.profiles)
        self.reader.assert_not_called()
        self.finalize.assert_not_called()
        self.client.run.assert_not_called()

    def test_active_edit_with_missing_rollout_requires_explicit_fresh_confirmation(self):
        self.active_session()
        next(self.home.glob("sessions/*/*/*/*.jsonl")).unlink()
        self.reader.return_value = "n"
        self.assertEqual(self.edit(), 0)
        self.assertIn("start Fresh", self.reader.call_args.args[0])
        self.finalize.assert_not_called()
        self.client.run.assert_not_called()

    def test_cancel_decline_or_unchanged_selection_never_interrupts(self):
        self.active_session()
        self.chooser.return_value = None
        self.assertEqual(self.edit(), 0)
        self.chooser.return_value = CodexProfiles()
        self.assertEqual(self.edit(), 0)
        self.chooser.return_value = self.profiles
        self.reader.return_value = "n"
        self.assertEqual(self.edit(), 0)
        self.finalize.assert_not_called()
        self.client.run.assert_not_called()

    def test_invalid_preparation_does_not_interrupt(self):
        self.active_session()
        self.validate.side_effect = PluginError("Codex rejected the configuration")
        self.assertEqual(self.edit(), 1)
        self.reader.assert_not_called()
        self.finalize.assert_not_called()

    def test_pane_replaced_during_selection_does_not_interrupt(self):
        self.active_session()

        def replace_shell(*_):
            self.client.process_info.return_value["shell_pid"] = 102
            return self.profiles

        self.chooser.side_effect = replace_shell
        self.assertEqual(self.edit(), 1)
        self.finalize.assert_not_called()
        self.client.run.assert_not_called()

    def test_failed_relaunch_leaves_previous_record_and_never_reports_new_profile(self):
        self.active_session()
        self.verify_started.side_effect = PluginError("launch did not start")
        self.assertEqual(self.edit(), 1)
        self.assertEqual(self.registry.all(), [self.record])
        self.client.report_workstream.assert_not_called()
