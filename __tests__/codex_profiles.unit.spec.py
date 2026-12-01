from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
import stat
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch

from herdr_ai_memory.codex_profiles import codex_home, discover_profiles, prepare_profiles, require_profiles
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import CodexProfiles
from herdr_ai_memory.selector import choose_codex_profiles


class CodexProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name) / "alternate codex home"
        self.home.mkdir()

    def write(self, name, body):
        path = self.home / f"{name}.config.toml"
        path.write_text(body, encoding="utf-8")
        return path

    def prepare(self, *names, resolver=None):
        def unexpected(*_):
            self.fail("unexpected profile conflict")

        return prepare_profiles(self.home, names, resolver or unexpected)

    def derived(self, selection):
        return self.home / f"{selection.identifier}.config.toml"

    def test_catalog_reloads_and_preserves_installed_spelling(self):
        self.assertEqual(codex_home({"CODEX_HOME": str(self.home)}), self.home)
        design = self.write("design", 'model = "design"')
        (self.home / "Design.config.toml").symlink_to(design.name)
        self.write("REA", 'model = "rea"')
        self.write("_staging", 'model = "valid"')
        self.write("release.2", 'model = "invalid-name"')
        self.write("designer", "# A commented-out profile\n")
        self.write("empty", "")
        self.write("malformed", "broken = [")
        self.write("herdr-ai-memory-ejected", 'model = "internal"')
        self.assertEqual(list(discover_profiles(self.home)), ["_staging", "design", "REA"])
        design.unlink()
        self.write("front", 'model = "front"')
        self.assertEqual(list(discover_profiles(self.home)), ["_staging", "front", "REA"])

    def test_default_and_single_profile(self):
        self.assertEqual(self.prepare(), CodexProfiles())
        installed = self.write("sds", 'model = "locally-edited"')
        selection = self.prepare("sds")
        self.assertEqual((selection.names, selection.identifier), (("sds",), "sds"))
        self.assertEqual(list(self.home.iterdir()), [installed])

    def test_combination_uses_installed_contents_and_retains_tool_identity(self):
        self.write("sds", """
model = "locally-edited-model"
marker = 2026-11-30
unicode = "ação"
[mcp_servers.shared]
command = "./bin/custom"
enabled = false
[plugins."sds@local"]
enabled = true
[[skills.config]]
name = "duplicate"
enabled = false
""")
        self.write("front", """
model = "extra"
[mcp_servers.shared]
command = "other"
enabled = true
[mcp_servers.front]
url = "http://localhost/"
[plugins."front@local"]
enabled = true
[[skills.config]]
name = "duplicate"
enabled = true
[[skills.config]]
name = "modern-web-guidance"
enabled = true
""")
        selection = self.prepare("sds", "front")
        path = self.derived(selection)
        document = tomllib.loads(path.read_text())
        self.assertEqual(document["model"], "locally-edited-model")
        self.assertEqual(document["unicode"], "ação")
        self.assertEqual(document["marker"], date(2026, 11, 30))
        self.assertEqual(document["mcp_servers"]["shared"], {"command": "./bin/custom", "enabled": False})
        self.assertEqual(set(document["mcp_servers"]), {"shared", "front"})
        self.assertEqual(set(document["plugins"]), {"sds@local", "front@local"})
        self.assertEqual(document["skills"]["config"], [
            {"name": "duplicate", "enabled": False}, {"name": "modern-web-guidance", "enabled": True},
        ])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(list(discover_profiles(self.home)), ["front", "sds"])
        require_profiles(selection)

    def test_conflicts_between_extras_offer_only_profile_names_and_key(self):
        self.write("REA", '[plugins."rea@local"]\nenabled = true')
        self.write("design", '[mcp_servers.extra]\ncommand = "relative-a"')
        self.write("work", '[mcp_servers.extra]\ncommand = "relative-b"')
        choose = Mock(return_value="work")
        selection = self.prepare("REA", "design", "work", resolver=choose)
        choose.assert_called_once_with('"mcp_servers"."extra"."command"', ("design", "work"))
        merged = tomllib.loads(self.derived(selection).read_text())
        self.assertEqual(merged["mcp_servers"]["extra"]["command"], "relative-b")

    def test_competing_transport_types_use_primary_transport(self):
        self.write("design", '[mcp_servers.penpot]\ncommand = "./penpot"')
        self.write("REA", '[mcp_servers.penpot]\nurl = "http://localhost"')
        selection = self.prepare("design", "REA")
        self.assertEqual(tomllib.loads(self.derived(selection).read_text())["mcp_servers"]["penpot"],
                         {"command": "./penpot"})

    def test_concurrent_compositions_share_only_identical_contents(self):
        primary = self.write("sds", 'model = "first"')
        self.write("front", 'model_reasoning_effort = "high"')
        with ThreadPoolExecutor(max_workers=4) as workers:
            selections = list(workers.map(lambda _: self.prepare("sds", "front"), range(8)))
        self.assertEqual(len({item.identifier for item in selections}), 1)
        first = selections[0]
        primary.write_text('model = "second"')
        second = self.prepare("sds", "front")
        self.assertNotEqual(first.identifier, second.identifier)
        self.assertEqual(tomllib.loads(self.derived(first).read_text())["model"], "first")
        self.assertEqual(tomllib.loads(self.derived(second).read_text())["model"], "second")

    def test_existing_user_file_at_derived_path_is_not_replaced(self):
        self.write("sds", 'model = "one"')
        self.write("front", 'model_reasoning_effort = "low"')
        selection = self.prepare("sds", "front")
        path = self.derived(selection)
        path.write_text('model = "user-edit"')
        with self.assertRaises(PluginError):
            self.prepare("sds", "front")
        with self.assertRaises(PluginError):
            require_profiles(selection)
        self.assertEqual(path.read_text(), 'model = "user-edit"')

    def test_codex_tui_state_keeps_the_saved_composition_reusable(self):
        primary = self.write("sds", 'model = "one"\n')
        self.write("front", 'model_reasoning_effort = "low"')
        single = self.prepare("sds")
        selection = self.prepare("sds", "front")
        path = self.derived(selection)
        for native_profile in (primary, path):
            with native_profile.open("a") as handle:
                handle.write('\n["tui" ]\nanimations = false\nscreen_reader_detection_done = true\n'
                             '["tui".model_availability_nux]\n"model-x" = 1\n')
        self.assertEqual(self.prepare("sds"), single)
        require_profiles(selection)
        self.assertEqual(self.prepare("sds", "front"), selection)
        path.unlink()
        require_profiles(selection)
        self.assertNotIn("tui", tomllib.loads(path.read_text()))

    def test_codex_model_migration_keeps_the_saved_composition_reusable(self):
        self.write("sds", 'model = "old-model"\nmodel_reasoning_effort = "high"\n')
        self.write("front", '[skills]\nconfig = [{name = "front", enabled = true}]\n')
        selection = self.prepare("sds", "front")
        path = self.derived(selection)
        updated = path.read_text().replace('"old-model"', '"new-model"').replace('"high"', '"medium"')
        updated += '\n[notice.model_migrations]\nold-model = "intermediate-model"\nintermediate-model = "new-model"\n'
        path.write_text(updated)

        require_profiles(selection)
        self.assertEqual(self.prepare("sds", "front"), selection)
        self.assertEqual(path.read_text(), updated)

        path.unlink()
        require_profiles(selection)
        restored = tomllib.loads(path.read_text())
        self.assertEqual(restored["model"], "old-model")
        self.assertEqual(restored["model_reasoning_effort"], "high")

    def test_codex_can_migrate_a_model_inherited_from_the_base_config(self):
        (self.home / "config.toml").write_text('model = "old-model"\n')
        self.write("front", '[skills]\nconfig = [{name = "front", enabled = true}]\n')
        self.write("sds", '[plugins."sds@local"]\nenabled = true\n')
        selection = self.prepare("front", "sds")
        with self.derived(selection).open("a") as handle:
            handle.write('model = "new-model"\nmodel_reasoning_effort = "high"\n'
                         '[notice.model_migrations]\nold-model = "new-model"\n')

        require_profiles(selection)
        self.assertEqual(self.prepare("sds", "front"), selection)

    def test_model_migration_does_not_allow_unrelated_profile_changes(self):
        self.write("sds", 'model = "old-model"\n')
        self.write("front", '[skills]\nconfig = [{name = "front", enabled = true}]\n')
        selection = self.prepare("sds", "front")
        path = self.derived(selection)
        updated = path.read_text().replace('"old-model"', '"new-model"')
        with self.subTest("a notice for an unrelated model"), self.assertRaises(PluginError):
            path.write_text(updated + '\n[notice.model_migrations]\nunrelated-model = "new-model"\n')
            require_profiles(selection)
        with self.subTest("a valid migration alongside another change"), self.assertRaises(PluginError):
            path.write_text(updated.replace('"enabled" = true', '"enabled" = false')
                            + '\n[notice.model_migrations]\nold-model = "new-model"\n')
            require_profiles(selection)

    def test_selector_tab_and_enter_choose_primary(self):
        self.write("sds", 'model = "sds"')
        self.write("front", 'model_reasoning_effort = "high"')
        answers = iter((("tab", "front"), ("tab", "sds"), ("enter", "sds"), ("enter", "sds")))

        def run_fzf(arguments, input, **options):
            key, name = next(answers)
            row = next(line for line in input.splitlines() if line.split("\t")[0] == name)
            return subprocess.CompletedProcess(arguments, 0, f"{key}\n{row}\n", "")

        with patch("herdr_ai_memory.codex_profiles.validate_profiles"):
            result = choose_codex_profiles(self.home, self.home, executor=run_fzf)
        self.assertEqual(result.names, ("sds", "front"))

    def test_selector_enter_without_marks_chooses_default_and_escape_cancels(self):
        self.write("REA", 'model = "rea"')
        enter = Mock(return_value=subprocess.CompletedProcess(["fzf"], 0, "enter\nREA\t[ ] REA\n", ""))
        escape = Mock(return_value=subprocess.CompletedProcess(["fzf"], 130, "", ""))
        self.assertFalse(choose_codex_profiles(self.home, self.home, executor=enter).names)
        self.assertIsNone(choose_codex_profiles(self.home, self.home, executor=escape))
