import json
import multiprocessing
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import CodexProfiles
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.sessions import HerdrSession

FIRST = HerdrSession("first", "/tmp/first/herdr.sock")
SECOND = HerdrSession("second", "/tmp/second/herdr.sock")


def save_concurrently(path, barrier, index):
    registry = LaunchRegistry(Path(path), FIRST if index % 2 else SECOND)
    barrier.wait(timeout=10)
    registry.save(LaunchRecord(f"work-{index}", "codex", "w1", "w1:p3", "/repo",
                               herdr_session=registry.session_id))


class RegistryTests(unittest.TestCase):
    def test_removed_launch_retains_profiles_by_workstream_and_herdr_session(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "launches.json"
            registry = LaunchRegistry(path, FIRST)
            profiles = CodexProfiles(("sds",), "sds", "a" * 64, str(Path(directory) / "codex"))
            source = LaunchRecord("source", "codex", "w1", "p1", "/repo",
                                  herdr_session=FIRST.socket_path, codex_profiles=profiles)
            registry.save(source)
            self.assertEqual(registry.find(Path("/repo"), "source").codex_profiles, profiles)
            destination = replace(source, workstream_name="destination", agent="claude", codex_profiles=None)
            registry.save(destination, replacing=source)
            self.assertEqual(registry.all(), [destination])
            self.assertEqual(registry.saved_codex_profiles(Path("/repo"), "source", None), profiles)
            self.assertIsNone(LaunchRegistry(path, SECOND).saved_codex_profiles(Path("/repo"), "source", None))

    def test_pre_profile_record_remains_default(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "launches.json"
            path.write_text(json.dumps([{"workstream_name": "feature", "agent": "codex",
                                        "workspace_id": "w1", "pane_id": "p1", "checkout_root": "/repo"}]))
            self.assertIsNone(LaunchRegistry(path).find(Path("/repo"), "feature").codex_profiles)

    def test_equal_workstream_names_in_different_projects_keep_separate_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = LaunchRegistry(Path(directory) / "launches.json", FIRST)
            first_id = "00000000-0000-0000-0000-000000000001"
            second_id = "00000000-0000-0000-0000-000000000002"
            first = LaunchRecord("shared", "codex", "w1", "w1:p3", "/repo", "default", "widget",
                                 herdr_session=FIRST.socket_path, ai_memory_project_id=first_id)
            second = replace(first, workspace_id="w2", pane_id="w2:p3", ai_memory_project_id=second_id)
            registry.save(first)
            registry.save(second)
            self.assertEqual(registry.find(Path("/repo"), "shared", first_id), first)
            self.assertEqual(registry.find(Path("/repo"), "shared", second_id), second)
            with self.assertRaises(PluginError):
                registry.find(Path("/repo"), "shared")
            registry.remove(Path("/repo"), "shared", first_id)
            self.assertEqual(registry.all(), [second])

    def test_colliding_local_ids_and_names_remain_scoped_during_save_find_and_remove(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "launches.json"
            first, second = LaunchRegistry(path, FIRST), LaunchRegistry(path, SECOND)
            launch = LaunchRecord("feature", "codex", "w1", "w1:p3", "/repo", herdr_session=FIRST.socket_path)
            first.save(launch)
            second.save(replace(launch, herdr_session=SECOND.socket_path))
            self.assertEqual(first.for_workspace("w1"), [launch])
            first.remove(Path("/repo"), "feature")
            self.assertEqual(second.find(Path("/repo"), "feature").herdr_session, SECOND.socket_path)
            with self.assertRaisesRegex(PluginError, "another Herdr session"):
                first.find(Path("/repo"), "feature")

    def test_concurrent_updates_preserve_every_session_record(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "launches.json"
            context = multiprocessing.get_context("fork")
            barrier = context.Barrier(8)
            children = [context.Process(target=save_concurrently, args=(str(path), barrier, index))
                        for index in range(8)]
            for child in children:
                child.start()
            for child in children:
                child.join(timeout=15)
                self.assertEqual(child.exitcode, 0)
            self.assertEqual({item.workstream_name for item in LaunchRegistry(path).all()},
                             {f"work-{index}" for index in range(8)})

    def test_legacy_records_survive_scoped_saves_and_conflicting_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "launches.json"
            old = LaunchRecord("feature", "codex", "w1", "w1:p3", "/repo")
            LaunchRegistry(path).save(old)
            registry = LaunchRegistry(path, FIRST)
            registry.save(replace(old, herdr_session=FIRST.socket_path))
            with self.assertRaisesRegex(PluginError, "changed during certification"):
                registry.claim_legacy(old)
            self.assertIn(old, LaunchRegistry(path).all())
            self.assertEqual(len(LaunchRegistry(path).all()), 2)

    def test_corrupt_registry_fails_without_overwriting_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "launches.json"
            for raw in ('not-json', '{}', '[{"workstream_name": 3}]'):
                path.write_text(raw)
                registry = LaunchRegistry(path, FIRST)
                record = LaunchRecord("new", "codex", "w1", "p1", "/repo",
                                      herdr_session=FIRST.socket_path)
                with self.assertRaisesRegex(PluginError, "expected valid record list"):
                    registry.save(record)
                self.assertEqual(path.read_text(), raw)
