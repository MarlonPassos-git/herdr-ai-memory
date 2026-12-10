import json
import shlex
import signal
import socket
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.agents import HARNESS_EXECUTABLES
from herdr_ai_memory.commands import build_agent_command
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.lifecycle import RunTerminator
from herdr_ai_memory.models import ActiveRunIdentity, CodexProfiles, Workstream
from herdr_ai_memory.processes import ProcessSnapshot, parse_local_lease_pid
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.sessions import HerdrSession

NATIVE_CODEX_SESSION = "12345678-1234-1234-1234-123456789abc"


class FakeProcfs:
    def __init__(self, checkout, exit_on_interrupt=True, finish_after_polls=None):
        """Build one certified wrapper/agent process tree."""
        self.exit_on_interrupt = exit_on_interrupt
        self.alive = True
        self.agent_alive = True
        self.finish_after_polls = finish_after_polls
        self.remaining_polls = None
        self.signals = []
        self.foreground_group = 700
        self.wrapper = ProcessSnapshot(
            700, 100, 700, "11", checkout,
            ("ai-memory", "run", "--workstream", "feature", "codex"), {},
        )
        environment = {"AI_MEMORY_RUN_ID": "00000000-0000-0000-0000-000000000001",
                       "AI_MEMORY_WORKSTREAM_ID": "00000000-0000-0000-0000-000000000002",
                       "AI_MEMORY_HOOK_URL": "http://memory.test"}
        self.child = ProcessSnapshot(701, 700, 700, "12", checkout, ("codex",), environment)
        self.helpers = {}

    def snapshot(self, pid):
        """Return fixture snapshots until termination."""
        if not self.alive:
            return None
        if pid == 700 and self.remaining_polls is not None:
            if self.remaining_polls == 0:
                self.alive = False
                return None
            self.remaining_polls -= 1
        if pid == 701 and not self.agent_alive:
            return None
        return {700: self.wrapper, 701: self.child,
                100: ProcessSnapshot(100, 1, 100, "1", Path("/"), ("sh",), {}),
                **self.helpers}.get(pid)

    def descends_from(self, pid, ancestor):
        """Model exact shell, wrapper, and child ancestry."""
        if pid != ancestor and pid in self.helpers:
            return self.descends_from(self.helpers[pid].parent_pid, ancestor)
        return (pid, ancestor) in {(700, 100), (701, 700)} or pid == ancestor

    def is_running(self, pid, start_ticks):
        current = self.snapshot(pid)
        return current is not None and current.start_ticks == start_ticks

    def signal_group(self, process_group, signal_number):
        """Record escalation and model configured signal exits."""
        self.signals.append((process_group, signal_number))
        if signal_number == signal.SIGKILL or (
            signal_number == signal.SIGTERM and self.exit_on_interrupt
        ):
            self.alive = False

    def interrupt(self):
        """Model immediate exit or agent-first wrapper finalization."""
        if self.exit_on_interrupt:
            self.alive = False
            return
        if self.finish_after_polls is not None:
            self.agent_alive = False
            self.remaining_polls = self.finish_after_polls


class FakeHerdr:
    def __init__(self, procfs):
        """Expose one pane and mutate only fixture liveness."""
        self.procfs = procfs
        self.interrupts = []
        self.exposes_wrapper = True
        self.labels = []

    def report_workstream(self, pane_id, name, *, profiles=None):
        self.labels.append((pane_id, name) if profiles is None else (pane_id, name, profiles))

    def list_panes(self, workspace_id):
        """Return one workspace-owned pane."""
        pane_id = "w1:p2" if self.exposes_wrapper else "w1:p9"
        return [{"pane_id": pane_id, "workspace_id": workspace_id}]

    def list_all_panes(self):
        """Expose verified wrapper location for actionable cross-workspace refusal."""
        return [{"pane_id": "w1:p2", "workspace_id": "w1"}] if self.exposes_wrapper else [
            {"pane_id": "w2:p2", "workspace_id": "w2"},
        ]

    def process_info(self, pane_id):
        """Return certified shell, process group, and child."""
        if pane_id == "w1:p9":
            return {"pane_id": pane_id, "shell_pid": 900, "foreground_process_group_id": 900,
                    "foreground_processes": []}
        processes = [{"pid": 701}] if self.procfs.agent_alive else []
        processes.extend({"pid": pid} for pid in self.procfs.helpers)
        return {"pane_id": pane_id, "shell_pid": 100,
                "foreground_process_group_id": self.procfs.foreground_group,
                "foreground_processes": processes}

    def interrupt(self, pane_id):
        """Record Ctrl-C and optionally finish gracefully."""
        self.interrupts.append(pane_id)
        self.procfs.interrupt()


class FakeApi:
    def __init__(self, failure=None):
        """Record official cancellation requests."""
        self.calls = []
        self.finalized = []
        self.failure = failure

    def cancel(self, identity, endpoint=None, token=None):
        """Record identity and simulate optional endpoint failure."""
        self.calls.append((identity.run_id, endpoint, token))
        if self.failure:
            raise PluginError(self.failure)

    def finalize_session(self, identity, workspace, project):
        """Record exact session finalization before orphan termination."""
        self.finalized.append((identity.native_session_id, workspace, project))
        return identity.native_session_id is not None


class LifecycleTests(unittest.TestCase):
    def test_id_launch_is_certified_and_recovered_by_exact_database_project(self):
        project_id = "00000000-0000-0000-0000-000000000003"
        row = replace(self.row, workspace_name="default", project_name="widget", project_id=project_id,
                      active_run=replace(self.row.active_run, project_id=project_id, scope_by_id=True))
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        command = build_agent_command("resume", "feature", "codex", workspace="default",
                                      project="widget", project_id=project_id)
        procfs.wrapper = replace(procfs.wrapper, argv=tuple(shlex.split(command)[2:]))
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        record = terminator.terminate(row, self.checkout, "w1", retain_launch=True)
        self.assertEqual(record.ai_memory_project_id, project_id)
        self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])

    def test_foreign_project_id_refuses_signals_even_when_names_match(self):
        project_id = "00000000-0000-0000-0000-000000000003"
        record = replace(self.registry.find(self.checkout, "feature"), ai_memory_project_id=project_id)
        self.registry.save(record)
        row = replace(self.row, project_id=project_id,
                      active_run=replace(self.row.active_run, project_id=project_id, scope_by_id=True))
        procfs = FakeProcfs(self.checkout)
        command = build_agent_command("resume", "feature", "codex", workspace="default",
                                      project_id="00000000-0000-0000-0000-000000000004")
        procfs.wrapper = replace(procfs.wrapper, argv=tuple(shlex.split(command)[2:]))
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        with self.assertRaises(PluginError):
            terminator.terminate(row, self.checkout, "w1")
        self.assertEqual(terminator.herdr.interrupts, [])
        self.assertEqual(procfs.signals, [])
        self.assertEqual(api.calls, [])

    def test_failed_pinned_orphan_finalization_never_signals_or_cancels_the_run(self):
        project_id = "00000000-0000-0000-0000-000000000003"
        record = replace(self.registry.find(self.checkout, "feature"), ai_memory_project_id=project_id)
        self.registry.save(record)
        row = replace(self.row, project_id=project_id,
                      active_run=replace(self.row.active_run, project_id=project_id, scope_by_id=True))
        procfs = FakeProcfs(self.checkout)
        procfs.agent_alive, procfs.foreground_group = False, 100
        command = build_agent_command("resume", "feature", "codex", workspace="default", project_id=project_id)
        procfs.wrapper = replace(procfs.wrapper, argv=tuple(shlex.split(command)[2:]))
        api = FakeApi()
        api.finalize_session = Mock(side_effect=PluginError("session end refused"))
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "session end refused"):
            terminator.terminate(row, self.checkout, "w1")
        self.assertEqual(procfs.signals, [])
        self.assertEqual(terminator.herdr.interrupts, [])
        self.assertEqual(api.calls, [])
        self.assertEqual(self.registry.all(), [record])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.checkout = Path(self.temporary.name).resolve()
        self.registry = LaunchRegistry(self.checkout / "launches.json")
        self.registry.save(LaunchRecord(
            "feature", "codex", "w1", "w1:p2", str(self.checkout), "default", "project",
        ))
        identity = ActiveRunIdentity(
            "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002",
            "codex", f"{socket.gethostname()}:700", self.checkout, "repo", "tree", "session-1",
        )
        self.row = Workstream("feature", "codex", 1, True, identity)

    def tearDown(self):
        """Remove registry fixture tree."""
        self.temporary.cleanup()

    def terminator(self, procfs, api, project_verifier=lambda *args: False):
        """Build deterministic lifecycle orchestration."""
        return RunTerminator(FakeHerdr(procfs), procfs, api, self.registry, lambda _: None,
                             lambda _: None, project_verifier)

    def test_verified_active_process_exits_gracefully_and_releases_run(self):
        procfs = FakeProcfs(self.checkout)
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        record = terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])
        self.assertEqual(api.calls[0][:2], (self.row.active_run.run_id, "http://memory.test"))
        self.assertEqual(record.pane_id, "w1:p2")
        self.assertIsNone(self.registry.find(self.checkout, "feature"))
        self.assertEqual(terminator.herdr.labels, [("w1:p2", None)])

    def test_new_workstream_process_is_verified_and_terminated(self):
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = ProcessSnapshot(
            700, 100, 700, "11", self.checkout,
            ("ai-memory", "run", "--new", "feature", "codex"), {},
        )
        api = FakeApi()
        self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")
        self.assertEqual((procfs.alive, len(api.calls)), (False, 1))

    def test_relaunch_termination_retains_certified_pane_provenance(self):
        procfs = FakeProcfs(self.checkout)
        api = FakeApi()
        expected = self.registry.find(self.checkout, "feature")
        terminator = self.terminator(procfs, api)
        record = terminator.terminate(self.row, self.checkout, "w1", retain_launch=True)
        self.assertEqual(terminator.herdr.labels, [])
        self.assertEqual(record, expected)
        self.assertEqual(self.registry.find(self.checkout, "feature"), expected)
        self.assertEqual((procfs.alive, len(api.calls)), (False, 1))
        self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])

    def test_codex_launches_with_default_daemon_behavior_are_verified_and_terminated(self):
        for action, fresh, scoped in (("new", False, False), ("resume", False, False),
                                      ("resume", True, False), ("new", False, True),
                                      ("resume", False, True), ("resume", True, True)):
            with self.subTest(action=action, fresh=fresh, scoped=scoped):
                record = LaunchRecord("feature", "codex", "w1", "w1:p2", str(self.checkout),
                                      "default" if scoped else None,
                                      "project" if scoped else None)
                self.registry.save(record)
                command = build_agent_command(action, "feature", "codex", fresh,
                                              record.ai_memory_workspace, record.ai_memory_project)
                procfs = FakeProcfs(self.checkout)
                procfs.wrapper = ProcessSnapshot(
                    700, 100, 700, "11", self.checkout, tuple(shlex.split(command)[2:]), {},
                )
                api = FakeApi()
                terminator = self.terminator(procfs, api)
                terminator.terminate(self.row, self.checkout, "w1")
                self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])
                self.assertEqual(len(api.calls), 1)
                self.assertIsNone(self.registry.find(self.checkout, "feature"))

    def test_default_codex_can_terminate_with_run_bound_helpers(self):
        procfs = FakeProcfs(self.checkout)
        procfs.helpers[702] = replace(procfs.child, pid=702, parent_pid=701, argv=("systemd-inhibit",))
        procfs.helpers[703] = replace(procfs.child, pid=703, parent_pid=702, argv=("sleep", "30"))
        api = FakeApi()
        terminator = self.terminator(procfs, api)

        terminator.terminate(self.row, self.checkout, "w1")

        self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])
        self.assertEqual(api.calls, [(self.row.active_run.run_id, "http://memory.test", None)])

    def test_default_codex_refuses_ambiguous_foreground_children_or_an_unexpected_profile(self):
        for parent, argv in ((700, ("codex",)), (701, ("codex", "-p", "other"))):
            with self.subTest(parent=parent, argv=argv):
                procfs = FakeProcfs(self.checkout)
                procfs.child = replace(procfs.child, argv=argv)
                procfs.helpers[702] = replace(procfs.child, pid=702, parent_pid=parent, argv=("sleep", "30"))
                api = FakeApi()
                terminator = self.terminator(procfs, api)

                with self.assertRaises(PluginError) as failure:
                    terminator.terminate(self.row, self.checkout, "w1")

                self.assertEqual(failure.exception.code, "foreground_agent_mismatch")
                self.assertEqual((terminator.herdr.interrupts, procfs.signals, api.calls), ([], [], []))

    def test_no_daemon_does_not_allow_unverified_arguments_or_scope(self):
        commands = (
            ("run", "--workstream", "feature", "codex", "--no-daemon", "--unknown"),
            ("run", "--workstream", "feature", "codex", "--no-daemon", "--no-daemon"),
            ("run", "--workstream", "feature", "--no-daemon", "codex"),
            ("run", "--workstream", "other", "codex", "--no-daemon"),
            ("run", "--workspace", "other", "--workstream", "feature", "codex", "--no-daemon"),
            ("run", "--workspace", "default", "--project", "other", "--workstream",
             "feature", "codex", "--no-daemon"),
            ("run", "--workstream", "feature", "claude", "--no-daemon"),
        )
        for command in commands:
            with self.subTest(command=command):
                procfs = FakeProcfs(self.checkout)
                procfs.wrapper = ProcessSnapshot(
                    700, 100, 700, "11", self.checkout, ("ai-memory", *command), {},
                )
                api = FakeApi()
                terminator = self.terminator(procfs, api)
                with self.assertRaisesRegex(PluginError, "expected ai-memory run"):
                    terminator.terminate(self.row, self.checkout, "w1")
                self.assertEqual((terminator.herdr.interrupts, procfs.signals, api.calls),
                                 ([], [], []))
                self.assertIsNotNone(self.registry.find(self.checkout, "feature"))

    def test_each_harness_launch_with_explicit_executable_can_terminate(self):
        for agent, executable in HARNESS_EXECUTABLES.items():
            with self.subTest(agent=agent):
                record = LaunchRecord("feature", agent, "w1", "w1:p2", str(self.checkout))
                self.registry.save(record)
                row = replace(self.row, latest_agent=agent,
                              active_run=replace(self.row.active_run, agent=agent))
                procfs = FakeProcfs(self.checkout)
                command = build_agent_command("resume", "feature", agent, fresh=True)
                procfs.wrapper = replace(procfs.wrapper, argv=tuple(shlex.split(command)[2:]))
                procfs.child = replace(procfs.child, argv=(executable,))
                api = FakeApi()
                terminator = self.terminator(procfs, api)

                terminator.terminate(row, self.checkout, "w1")

                self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])
                self.assertEqual(len(api.calls), 1)
                self.assertIsNone(self.registry.find(self.checkout, "feature"))

    def test_profile_launch_certifies_only_its_recorded_argv_and_clears_label(self):
        home = self.checkout / "codex home"
        profiles = CodexProfiles(("sds",), "sds", "a" * 64, str(home))
        record = replace(self.registry.all()[0], codex_profiles=profiles)
        self.registry.save(record)
        for action, fresh, or_new in (("new", False, False), ("resume", False, False),
                                      ("resume", True, False), ("resume", True, True)):
            with self.subTest(action=action, fresh=fresh, or_new=or_new):
                procfs = FakeProcfs(self.checkout)
                command = shlex.split(build_agent_command(action, "feature", "codex", fresh,
                                                           "default", "project", codex_profiles=profiles,
                                                           or_new=or_new))
                self.assertEqual(command[2], f"CODEX_HOME={home}")
                self.assertEqual(command[-2:], ["-p", "sds"])
                procfs.wrapper = replace(procfs.wrapper, argv=tuple(command[3:]),
                                         environment={"CODEX_HOME": str(home)})
                procfs.child = replace(procfs.child, argv=("codex", "-p", "sds"))
                api = FakeApi()
                terminator = self.terminator(procfs, api)
                terminator.certify_live(record, self.row)
                for argv in (command[3:-1] + ["front"], command[3:] + ["--extra"], command[3:-2]):
                    procfs.wrapper = replace(procfs.wrapper, argv=tuple(argv))
                    with self.assertRaisesRegex(PluginError, "expected ai-memory run"):
                        terminator.certify_live(record, self.row)
                procfs.wrapper = replace(procfs.wrapper, argv=tuple(command[3:]))
                terminator.terminate(self.row, self.checkout, "w1", retain_launch=True)
                self.assertEqual(terminator.herdr.labels, [("w1:p2", "feature", CodexProfiles())])

    def test_existing_launch_without_resume_id_can_certify_and_terminate_exact_codex_resume(self):
        record, row, procfs = self.existing_codex_resume()
        api = FakeApi()
        terminator = self.terminator(procfs, api)

        terminator.certify_live(record, row)
        self.assertEqual(self.registry.find(self.checkout, "feature"), record)
        terminator.terminate(row, self.checkout, "w1")

        self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])
        self.assertEqual(api.calls, [(row.active_run.run_id, "http://memory.test", None)])
        self.assertIsNone(self.registry.find(self.checkout, "feature"))

    def test_codex_resume_refuses_signals_when_session_or_arguments_do_not_match(self):
        record, row, procfs = self.existing_codex_resume()
        foreign_id = "12345678-1234-1234-1234-123456789abd"
        argv = procfs.wrapper.argv
        for mismatch, active_id, wrapper_argv, recorded_id in (
            ("foreign session", foreign_id, argv, None),
            ("missing session", None, argv, None),
            ("invalid session", "last", (*argv[:-1], "last"), None),
            ("extra argument", NATIVE_CODEX_SESSION, (*argv, "-p", "sds"), None),
            ("recorded session conflicts", NATIVE_CODEX_SESSION, argv, foreign_id),
        ):
            with self.subTest(mismatch=mismatch):
                stored = replace(record, codex_resume_id=recorded_id)
                self.registry.save(stored)
                active = replace(row, active_run=replace(row.active_run, native_session_id=active_id))
                procfs.wrapper = replace(procfs.wrapper, argv=wrapper_argv)
                api = FakeApi()
                terminator = self.terminator(procfs, api)

                with self.assertRaisesRegex(PluginError, "expected ai-memory run with exact arguments"):
                    terminator.terminate(active, self.checkout, "w1")

                self.assertEqual((terminator.herdr.interrupts, procfs.signals, api.calls, api.finalized),
                                 ([], [], [], []))
                self.assertEqual(self.registry.find(self.checkout, "feature"), stored)

    def test_unrecorded_codex_resume_requires_live_foreground_agent(self):
        record, row, procfs = self.existing_codex_resume()
        procfs.agent_alive = False
        for foreground_group in (700, 100):
            with self.subTest(foreground_group=foreground_group):
                procfs.foreground_group = foreground_group
                api = FakeApi()
                terminator = self.terminator(procfs, api)

                with self.assertRaises(PluginError):
                    terminator.terminate(row, self.checkout, "w1")

                self.assertEqual((terminator.herdr.interrupts, procfs.signals, api.calls, api.finalized),
                                 ([], [], [], []))
                self.assertEqual(self.registry.find(self.checkout, "feature"), record)

    def existing_codex_resume(self):
        """Model a scoped launch that predates recording the native resume ID."""
        session = HerdrSession("main", str(self.checkout / "herdr.sock"))
        record = replace(self.registry.find(self.checkout, "feature"), herdr_session=session.socket_path)
        self.registry = LaunchRegistry(self.checkout / "scoped-launches.json", session)
        self.registry.save(record)
        row = replace(self.row, active_run=replace(self.row.active_run, native_session_id=NATIVE_CODEX_SESSION))
        procfs = FakeProcfs(self.checkout)
        command = build_agent_command("resume", "feature", "codex", workspace="default", project="project",
                                      codex_resume_id=NATIVE_CODEX_SESSION)
        procfs.wrapper = replace(procfs.wrapper, argv=tuple(shlex.split(command)[2:]),
                                 environment={"HERDR_SOCKET_PATH": session.socket_path})
        procfs.child = replace(procfs.child, argv=("codex", "resume", NATIVE_CODEX_SESSION))
        return record, row, procfs

    def legacy_profile_launch(self):
        record, row, procfs = self.existing_codex_resume()
        home = self.checkout / ".codex"
        rollouts = home / "sessions" / "2026" / "11" / "30"
        rollouts.mkdir(parents=True)
        (rollouts / f"rollout-fixture-{NATIVE_CODEX_SESSION}.jsonl").write_text(json.dumps({
            "type": "session_meta", "payload": {"id": NATIVE_CODEX_SESSION, "cwd": str(self.checkout)},
        }) + "\n")
        (home / "design.config.toml").write_text('model = "fixture"')
        self.enterContext(patch("herdr_ai_memory.lifecycle.codex_home", return_value=home))
        procfs.wrapper = replace(procfs.wrapper, argv=(
            "ai-memory", "run", "--executable", "codex", "--workspace", "default",
            "--project", "project", "--workstream", "feature", "--fresh", "codex", "--profile", "design",
        ), environment={**procfs.wrapper.environment, "HOME": str(home.parent)})
        procfs.child = replace(procfs.child, argv=("codex", "--profile", "design"),
                               environment={**procfs.child.environment, "HOME": str(home.parent)})
        return record, row, procfs

    def test_fresh_reuses_the_certified_legacy_profile_and_keeps_it_for_retry(self):
        record, row, procfs = self.legacy_profile_launch()
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        live = terminator.certify_live(record, row)
        self.assertEqual(live.codex_profiles.names, ("design",))
        self.assertEqual(self.registry.all(), [record])
        self.assertEqual(terminator.herdr.interrupts, [])

        retained = terminator.terminate(row, self.checkout, "w1", retain_launch=True)
        self.assertEqual(retained, live)
        self.assertEqual(self.registry.all(), [retained])
        self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])
        self.assertEqual(len(api.calls), 1)
        command = build_agent_command(
            "resume", retained.workstream_name, "codex", True, retained.ai_memory_workspace,
            retained.ai_memory_project, codex_profiles=retained.codex_profiles,
        )
        self.assertIn(f"CODEX_HOME={self.checkout / '.codex'}", shlex.split(command))
        self.assertEqual(shlex.split(command)[-6:], ["--workstream", "feature", "--fresh", "codex", "-p", "design"])

    def test_legacy_profile_survives_a_cancel_failure_after_the_wrapper_exits(self):
        record, row, procfs = self.legacy_profile_launch()
        procfs.exit_on_interrupt = False
        api = FakeApi(failure="cancel failed")
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "cancel failed"):
            terminator.terminate(row, self.checkout, "w1", retain_launch=True)
        self.assertFalse(procfs.alive)
        self.assertEqual(procfs.signals, [(700, signal.SIGTERM), (700, signal.SIGKILL)])
        api.failure = None
        retained = terminator.terminate(row, self.checkout, "w1", retain_launch=True)
        self.assertEqual((retained.pane_id, retained.codex_profiles.names), (record.pane_id, ("design",)))
        self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])

    def test_legacy_profile_must_match_the_record_wrapper_foreground_child_and_conversation(self):
        record, row, procfs = self.legacy_profile_launch()
        wrapper, child = procfs.wrapper, procfs.child
        invalid_wrappers = {
            "unscoped command": replace(wrapper, argv=(*wrapper.argv[:4], *wrapper.argv[8:])),
            "extra option": replace(wrapper, argv=(*wrapper.argv[:-2], "--extra", *wrapper.argv[-2:])),
            "missing profile": replace(wrapper, argv=(*wrapper.argv[:-1], "uninstalled")),
            "wrong home": replace(wrapper, environment={**wrapper.environment, "CODEX_HOME": "/other"}),
            "foreign socket": replace(wrapper, environment={**wrapper.environment, "HERDR_SOCKET_PATH": "/other"}),
        }
        invalid_children = {
            "child profile": replace(child, argv=("codex", "--profile", "other")),
            "extra child option": replace(child, argv=("codex", "--extra", "--profile", "design")),
            "child home": replace(child, environment={**child.environment, "CODEX_HOME": "/other"}),
            "foreign run": replace(child, environment={**child.environment, "AI_MEMORY_RUN_ID": "other"}),
        }
        for mismatch in (*invalid_wrappers, *invalid_children, "explicit default", "recorded profile", "different pane",
                         "unlinked session", "orphan", "missing record"):
            with self.subTest(mismatch=mismatch):
                procfs.wrapper = invalid_wrappers.get(mismatch, wrapper)
                procfs.child = invalid_children.get(mismatch, child)
                procfs.agent_alive = mismatch != "orphan"
                api = FakeApi()
                terminator = self.terminator(procfs, api)
                terminator.herdr.exposes_wrapper = mismatch != "different pane"
                active = row
                if mismatch == "unlinked session":
                    active = replace(row, active_run=replace(row.active_run, native_session_id=None))
                if mismatch == "missing record":
                    self.registry.remove(self.checkout, record.workstream_name)
                elif mismatch == "explicit default":
                    self.registry.save(replace(record, codex_profiles=CodexProfiles()))
                elif mismatch == "recorded profile":
                    profiles = CodexProfiles(("design",), "design", "a" * 64, str(self.checkout / ".codex"))
                    self.registry.save(replace(record, codex_profiles=profiles))
                else:
                    self.registry.save(record)
                before = self.registry.all()
                with self.assertRaises(PluginError):
                    terminator.terminate(active, self.checkout, "w1", retain_launch=True)
                self.assertEqual((terminator.herdr.interrupts, procfs.signals, api.calls, api.finalized),
                                 ([], [], [], []))
                self.assertEqual(self.registry.all(), before)

    def test_recovery_does_not_infer_a_profile_from_unrecorded_process_arguments(self):
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = replace(procfs.wrapper, argv=(
            "ai-memory", "run", "--executable", "codex", "--workstream", "feature", "codex", "-p", "sds",
        ))
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "expected ai-memory run"):
            terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual(api.calls, [])
        self.assertEqual(terminator.herdr.interrupts, [])
        self.assertEqual(self.registry.all(), [])

    def test_explicit_executable_rejects_paths_wrong_harness_and_extra_arguments(self):
        commands = (
            ("run", "--executable", "/tmp/codex", "--workstream", "feature", "codex"),
            ("run", "--executable", "claude", "--workstream", "feature", "codex"),
            ("run", "--executable", "codex", "--executable", "codex", "--workstream", "feature", "codex"),
            ("run", "--executable", "codex", "--workstream", "feature", "codex", "--unknown"),
            ("run", "--executable", "codex", "--workstream", "other", "codex"),
            ("run", "--workstream", "feature", "codex", "--executable", "codex"),
        )
        for command in commands:
            with self.subTest(command=command):
                procfs = FakeProcfs(self.checkout)
                procfs.wrapper = replace(procfs.wrapper, argv=("ai-memory", *command))
                api = FakeApi()
                terminator = self.terminator(procfs, api)

                with self.assertRaisesRegex(PluginError, "expected ai-memory run"):
                    terminator.terminate(self.row, self.checkout, "w1")

                self.assertEqual((terminator.herdr.interrupts, procfs.signals, api.calls),
                                 ([], [], []))
                self.assertIsNotNone(self.registry.find(self.checkout, "feature"))

    def test_legacy_codex_launch_with_no_daemon_can_still_terminate(self):
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = replace(procfs.wrapper, argv=(*procfs.wrapper.argv, "--no-daemon"))
        api = FakeApi()

        self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")

        self.assertEqual(len(api.calls), 1)
        self.assertIsNone(self.registry.find(self.checkout, "feature"))

    def test_scoped_new_worktree_process_is_verified_and_terminated(self):
        self.registry.save(LaunchRecord(
            "feature", "codex", "w1", "w1:p2", str(self.checkout),
            "default", "sdsla-biome-config",
        ))
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = ProcessSnapshot(
            700, 100, 700, "11", self.checkout,
            ("ai-memory", "run", "--workspace", "default", "--project",
             "sdsla-biome-config", "--new", "feature", "codex"), {},
        )
        api = FakeApi()
        self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")
        self.assertEqual((procfs.alive, len(api.calls)), (False, 1))

    def test_missing_process_uses_official_cancel_for_recorded_stale_lease(self):
        procfs = FakeProcfs(self.checkout)
        procfs.alive = False
        api = FakeApi()
        self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")
        self.assertEqual(api.calls, [(self.row.active_run.run_id, None, None)])

    def test_missing_record_is_recovered_from_verified_current_workspace_pane(self):
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])
        self.assertEqual(len(api.calls), 1)

    def test_workspace_selected_run_is_recovered_with_launch_scope(self):
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = ProcessSnapshot(
            700, 100, 700, "11", self.checkout,
            ("ai-memory", "run", "--workspace", "eengs-6426", "codex", "--fresh"), {},
        )
        row = Workstream("default", "codex", 1, True, self.row.active_run, "eengs-6426")
        record = self.terminator(procfs, FakeApi()).terminate(row, self.checkout, "w1")
        self.assertEqual((record.workstream_name, record.ai_memory_workspace),
                         ("default", "eengs-6426"))

    def test_missing_record_refuses_process_outside_current_workspace(self):
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        terminator.herdr.exposes_wrapper = False
        with self.assertRaisesRegex(PluginError, "belongs to workspace 'w2'.*herdr workspace focus w2"):
            terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual((terminator.herdr.interrupts, api.calls), ([], []))

    def test_missing_record_recovers_database_project_scope_before_termination(self):
        for explicit_executable in (False, True):
            with self.subTest(explicit_executable=explicit_executable):
                self.registry.remove(self.checkout, "feature")
                procfs = FakeProcfs(self.checkout)
                command = ("ai-memory", "run", "--workspace", "default", "--project",
                           "project", "--workstream", "feature", "--fresh", "codex", "--no-daemon")
                if explicit_executable:
                    command = (*command[:2], "--executable", "codex", *command[2:])
                procfs.wrapper = replace(procfs.wrapper, argv=command)
                row = replace(self.row, project_name="project")
                api = FakeApi()
                terminator = self.terminator(procfs, api)

                record = terminator.terminate(row, self.checkout, "w1")

                self.assertEqual((record.ai_memory_workspace, record.ai_memory_project),
                                 ("default", "project"))
                self.assertEqual(terminator.herdr.interrupts, ["w1:p2"])
                self.assertEqual(len(api.calls), 1)

    def test_missing_record_refuses_unverified_project_without_side_effects(self):
        for project in (None, "other"):
            with self.subTest(project=project):
                self.registry.remove(self.checkout, "feature")
                procfs = FakeProcfs(self.checkout)
                procfs.wrapper = replace(procfs.wrapper, argv=(
                    "ai-memory", "run", "--workspace", "default", "--project", "project",
                    "--workstream", "feature", "--fresh", "codex", "--no-daemon",
                ))
                row = replace(self.row, project_name=project)
                api = FakeApi()
                terminator = self.terminator(procfs, api)

                with self.assertRaisesRegex(PluginError, "expected"):
                    terminator.terminate(row, self.checkout, "w1")

                self.assertEqual((terminator.herdr.interrupts, procfs.signals, api.calls),
                                 ([], [], []))
                self.assertIsNone(self.registry.find(self.checkout, "feature"))

    def test_missing_record_certifies_cli_project_alias_by_exact_workstream_id(self):
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = replace(procfs.wrapper, argv=(
            "ai-memory", "run", "--executable", "codex", "--workspace", "default",
            "--project", "project", "--workstream", "feature", "--fresh", "codex", "--no-daemon",
        ))
        row = replace(self.row, project_name="operator-project")
        verified = []

        def verify(project, workspace, workstream_id, checkout):
            verified.append((project, workspace, workstream_id, checkout))
            return True

        api = FakeApi()
        record = self.terminator(procfs, api, verify).terminate(row, self.checkout, "w1")

        self.assertEqual(verified, [("project", "default", row.active_run.workstream_id, self.checkout)])
        self.assertEqual(record.ai_memory_project, "project")
        self.assertEqual(len(api.calls), 1)

    def test_missing_record_rejects_invalid_command_before_project_alias_lookup(self):
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = replace(procfs.wrapper, argv=(
            "ai-memory", "run", "--workspace", "default", "--project", "project",
            "--workstream", "feature", "codex", "--unknown",
        ))
        row = replace(self.row, project_name="operator-project")
        api = FakeApi()
        verified = []

        def verify(*args):
            verified.append(args)
            return True

        terminator = self.terminator(procfs, api, verify)
        with self.assertRaisesRegex(PluginError, "expected ai-memory run"):
            terminator.terminate(row, self.checkout, "w1")

        self.assertEqual((verified, terminator.herdr.interrupts, procfs.signals, api.calls),
                         ([], [], [], []))
        self.assertIsNone(self.registry.find(self.checkout, "feature"))

    def test_missing_process_without_record_releases_stale_lease(self):
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        procfs.alive = False
        api = FakeApi()
        self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")
        self.assertEqual(api.calls, [(self.row.active_run.run_id, None, None)])

    def test_unverified_process_and_other_checkout_fail_without_side_effects(self):
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = ProcessSnapshot(700, 100, 700, "11", self.checkout, ("unrelated",), {})
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "expected ai-memory run"):
            terminator.terminate(self.row, self.checkout, "w1")
        with self.assertRaisesRegex(PluginError, "launch ownership"):
            terminator.terminate(self.row, self.checkout / "other", "w1")
        self.assertEqual((terminator.herdr.interrupts, api.calls, procfs.signals), ([], [], []))

    def test_persistent_process_escalates_only_after_revalidation(self):
        procfs = FakeProcfs(self.checkout, exit_on_interrupt=False)
        api = FakeApi()
        self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")
        self.assertEqual(procfs.signals, [(700, signal.SIGTERM), (700, signal.SIGKILL)])
        self.assertEqual(len(api.calls), 1)

    def test_sigterm_exit_with_unreadable_environment_releases_run(self):
        procfs = FakeProcfs(self.checkout, exit_on_interrupt=False)
        api = FakeApi()
        snapshot = procfs.snapshot
        polls = iter((True, False))

        def readable_before_signal(pid):
            if procfs.signals:
                raise PluginError("expected readable Linux /proc identity: Permission denied")
            return snapshot(pid)

        def running_until_exit(pid, start_ticks):
            return next(polls) if procfs.signals else True

        with patch.object(procfs, "snapshot", side_effect=readable_before_signal), patch.object(
            procfs, "is_running", side_effect=running_until_exit,
        ):
            self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")
        self.assertEqual(procfs.signals, [(700, signal.SIGTERM)])
        self.assertEqual(len(api.calls), 1)
        self.assertIsNone(self.registry.find(self.checkout, "feature"))

    def test_agent_exit_allows_wrapper_to_finish_capture_before_escalation(self):
        procfs = FakeProcfs(self.checkout, exit_on_interrupt=False, finish_after_polls=15)
        api = FakeApi()
        self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")
        self.assertEqual(procfs.signals, [])
        self.assertEqual(len(api.calls), 1)

    def test_ctrl_c_agent_exit_terminates_recorded_orphan_without_interrupting_shell(self):
        procfs = FakeProcfs(self.checkout)
        procfs.agent_alive = False
        procfs.foreground_group = 100
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual(terminator.herdr.interrupts, [])
        self.assertEqual(api.finalized, [("session-1", "default", "project")])
        self.assertEqual(procfs.signals, [(700, signal.SIGTERM)])
        self.assertEqual(len(api.calls), 1)

    def test_unregistered_orphaned_wrapper_remains_fail_closed(self):
        self.registry.remove(self.checkout, "feature")
        procfs = FakeProcfs(self.checkout)
        procfs.agent_alive = False
        procfs.foreground_group = 100
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "expected exactly one verified pane"):
            terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual((procfs.signals, api.calls), ([], []))

    def test_cancel_failure_keeps_provenance_and_reports_error(self):
        procfs = FakeProcfs(self.checkout)
        api = FakeApi("endpoint unavailable")
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "endpoint unavailable"):
            terminator.terminate(self.row, self.checkout, "w1")
        self.assertIsNotNone(self.registry.find(self.checkout, "feature"))

    def test_legacy_launch_is_migrated_only_after_live_session_and_full_process_certification(self):
        session = HerdrSession("first", "/tmp/first/herdr.sock")
        self.registry = LaunchRegistry(self.registry.path, session)
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = replace(procfs.wrapper, environment={"HERDR_SOCKET_PATH": session.socket_path})
        api = FakeApi()
        recovered = self.terminator(procfs, api).terminate(self.row, self.checkout, "w1")
        self.assertEqual(recovered.herdr_session, session.socket_path)
        self.assertEqual(len(api.calls), 1)
        self.assertEqual(self.registry.all(), [])

    def test_legacy_stale_lease_cannot_be_assigned_to_current_session(self):
        self.registry = LaunchRegistry(self.registry.path, HerdrSession("first", "/tmp/first/herdr.sock"))
        procfs = FakeProcfs(self.checkout)
        procfs.alive = False
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "cannot certify.*without a live process"):
            terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual(api.calls, [])
        self.assertIsNone(self.registry.find(self.checkout, "feature").herdr_session)

    def test_matching_pane_ids_cannot_certify_a_wrapper_from_another_server(self):
        self.registry = LaunchRegistry(self.registry.path, HerdrSession("first", "/tmp/first/herdr.sock"))
        procfs = FakeProcfs(self.checkout)
        procfs.wrapper = replace(procfs.wrapper, environment={"HERDR_SOCKET_PATH": "/tmp/second/herdr.sock"})
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "certified Herdr socket"):
            terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual((api.calls, procfs.signals, terminator.herdr.interrupts), ([], [], []))

    def test_foreign_record_is_not_cancelled_even_when_its_process_disappeared(self):
        self.registry.remove(self.checkout, "feature")
        self.registry.save(LaunchRecord("feature", "codex", "w1", "w1:p2", str(self.checkout),
                                       herdr_session="/tmp/second/herdr.sock"))
        self.registry = LaunchRegistry(self.registry.path, HerdrSession("first", "/tmp/first/herdr.sock"))
        procfs = FakeProcfs(self.checkout)
        procfs.alive = False
        api = FakeApi()
        terminator = self.terminator(procfs, api)
        with self.assertRaisesRegex(PluginError, "another Herdr session"):
            terminator.terminate(self.row, self.checkout, "w1")
        self.assertEqual(api.calls, [])


class LeaseOwnerTests(unittest.TestCase):
    def test_parser_accepts_local_identity_and_rejects_other_shapes(self):
        self.assertEqual(parse_local_lease_pid("local:42", {"local"}), 42)
        for owner in ("remote:42", "local:not-a-pid", "missing-separator"):
            with self.subTest(owner=owner), self.assertRaisesRegex(PluginError, repr(owner)):
                parse_local_lease_pid(owner, {"local"})
