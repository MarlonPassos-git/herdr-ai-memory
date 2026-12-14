import stat
import subprocess
import tempfile
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from herdr_ai_memory.codex_profiles import (
    codex_home,
    discover_profiles,
    interactive_profiles,
    prepare_profiles,
    require_profiles,
)
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.models import CodexProfiles, Selection
from herdr_ai_memory.selector import WorkstreamSelector, choose_codex_profiles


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

    def prepare(self, *names):
        return prepare_profiles(self.home, names)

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

    def test_generated_profiles_complete_mcp_overrides_with_base_transports(self):
        (self.home / "config.toml").write_text("""
[mcp_servers.local]
command = "./run-fixture"
enabled = false
[mcp_servers.local.env]
FIXTURE = "base-only"
[mcp_servers.remote]
url = "https://example.test/mcp"
enabled = true
[mcp_servers.unselected]
command = "other"
""")
        overrides = "[mcp_servers.local]\nenabled = true\n[mcp_servers.remote]\nenabled = false\n"
        installed = self.write("back", overrides)
        self.write("sds", 'model = "fixture-model"')
        for names in (("back",), ("back", "sds")):
            with self.subTest(names=names):
                selection = self.prepare(*names)
                self.assertTrue(selection.identifier.startswith("herdr-ai-memory-"))
                servers = tomllib.loads(self.derived(selection).read_text())["mcp_servers"]
                self.assertEqual(servers, {
                    "local": {"enabled": True, "command": "./run-fixture"},
                    "remote": {"enabled": False, "url": "https://example.test/mcp"},
                })
                require_profiles(selection)
        self.assertEqual(installed.read_text(), overrides)

    def test_saved_composition_recovers_its_inherited_transport_and_keeps_codex_state(self):
        self.write("back", '[mcp_servers.local]\nenabled = true')
        self.write("sds", 'model = "old-model"')
        selection = self.prepare("back", "sds")
        path = self.derived(selection)
        snapshot = self.home / f".{selection.identifier}.toml"
        original = snapshot.read_bytes()
        active = path.read_text().replace('"old-model"', '"new-model"')
        path.write_text(active + '\n[notice.model_migrations]\nold-model = "new-model"\n')
        (self.home / "config.toml").write_text('[mcp_servers.local]\ncommand = "fixture"\nenabled = false')

        require_profiles(selection)
        require_profiles(selection)

        repaired = tomllib.loads(path.read_text())
        self.assertEqual(repaired["model"], "new-model")
        self.assertEqual(repaired["mcp_servers"]["local"], {"command": "fixture", "enabled": True})
        self.assertEqual(snapshot.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        path.unlink()
        require_profiles(selection)
        restored = tomllib.loads(path.read_text())
        self.assertEqual(restored["mcp_servers"], repaired["mcp_servers"])
        self.assertEqual(restored["model"], "old-model")

    def test_legacy_transport_repair_refuses_an_unrelated_edit(self):
        self.write("back", '[mcp_servers.local]\nenabled = true')
        self.write("sds", 'model = "old-model"')
        selection = self.prepare("back", "sds")
        path = self.derived(selection)
        changed = path.read_text().replace('"old-model"', '"other-model"')
        path.write_text(changed)
        (self.home / "config.toml").write_text('[mcp_servers.local]\ncommand = "fixture"')

        with self.assertRaises(PluginError):
            require_profiles(selection)

        self.assertEqual(path.read_text(), changed)

    def test_profile_can_be_reused_after_codex_saves_the_default_model_and_effort(self):
        self.write("back", '[mcp_servers.local]\nenabled = true')
        self.write("sds", 'model = "old-model"\nmodel_reasoning_effort = "high"')
        (self.home / "config.toml").write_text('[mcp_servers.local]\ncommand = "fixture"')
        selection = self.prepare("back", "sds")
        path = self.derived(selection)
        saved = path.read_text().replace('"old-model"', '"chosen-model"').replace('"high"', '"medium"')
        path.write_text(saved + '\n[notice.model_migrations]\nold-model = "suggested-model"\n')

        require_profiles(selection)
        self.assertEqual(self.prepare("back", "sds"), selection)
        self.assertEqual(tomllib.loads(path.read_text())["model"], "chosen-model")

    def test_profile_preserves_model_specific_reasoning_effort(self):
        self.write("front", 'model = "fixture"\nmodel_reasoning_effort = "low"')
        self.write("svelte", '[mcp_servers.local]\ncommand = "server"')
        selection = self.prepare("front", "svelte")
        path = self.derived(selection)
        original = path.read_text()
        for effort in ("persistent", "future-effort"):
            with self.subTest(effort=effort):
                saved = original.replace('"low"', f'"{effort}"')
                path.write_text(saved)
                require_profiles(selection, unchanged=True)
                self.assertEqual(self.prepare("front", "svelte"), selection)
                self.assertEqual(path.read_text(), saved)

    def test_saved_effort_must_be_valid_and_cannot_mask_other_changes(self):
        self.write("front", 'model = "fixture"')
        self.write("svelte", '[mcp_servers.local]\ncommand = "server"')
        selection = self.prepare("front", "svelte")
        path = self.derived(selection)
        original = path.read_text()
        for value in ('""', '"   "', 'true', '"persistent"'):
            with self.subTest(value=value):
                edited = original + f'model_reasoning_effort = {value}\n'
                if value == '"persistent"':
                    edited = edited.replace('"server"', '"other"')
                path.write_text(edited)
                with self.assertRaises(PluginError):
                    require_profiles(selection)
                self.assertEqual(path.read_text(), edited)

    def test_profile_can_be_reused_after_codex_saves_fast_mode(self):
        self.write("chrome-extension", '[mcp_servers.browser]\ncommand = "fixture"')
        self.write("front", '[plugins."front@local"]\nenabled = true')
        selection = self.prepare("chrome-extension", "front")
        path = self.derived(selection)
        saved = path.read_text() + ('service_tier = "fast"\n'
                                    '[projects."/fixture/repo"]\ntrust_level = "trusted"\n')
        path.write_text(saved)

        self.assertEqual(self.prepare("chrome-extension", "front"), selection)
        require_profiles(selection, unchanged=True)
        self.assertEqual(path.read_text(), saved)

    def test_profile_can_be_reused_after_codex_changes_or_clears_a_configured_service_tier(self):
        self.write("chrome-extension", '[mcp_servers.browser]\ncommand = "fixture"')
        self.write("front", 'service_tier = "fast"')
        selection = self.prepare("chrome-extension", "front")
        path = self.derived(selection)
        original = path.read_text()
        without_tier = original.replace('"service_tier" = "fast"\n', "")
        for tier in ('service_tier = "default"\n', 'service_tier = "flex"\n', ""):
            with self.subTest(tier=tier):
                saved = without_tier + tier
                path.write_text(saved)

                require_profiles(selection)
                self.assertEqual(self.prepare("chrome-extension", "front"), selection)
                self.assertEqual(path.read_text(), saved)

    def test_service_tier_changes_are_checked_alongside_the_rest_of_the_profile(self):
        self.write("chrome-extension", '[mcp_servers.browser]\ncommand = "fixture"')
        self.write("front", '[plugins."front@local"]\nenabled = true')
        selection = self.prepare("chrome-extension", "front")
        path = self.derived(selection)
        original = path.read_text()
        changes = {
            "blank tier": original + 'service_tier = "  "\n',
            "invalid identifier": original + 'service_tier = "two words"\n',
            "invalid tier type": original + 'service_tier = true\n',
            "changed MCP server": original.replace('"fixture"', '"other"') + 'service_tier = "fast"\n',
        }
        for scenario, changed in changes.items():
            with self.subTest(scenario=scenario):
                path.write_text(changed)

                with self.assertRaises(PluginError):
                    require_profiles(selection)
                self.assertEqual(path.read_text(), changed)

    def test_model_and_interface_preferences_can_change_or_be_cleared(self):
        self.write("front", 'model = "fixture"\nmodel_reasoning_effort = "persistent"')
        self.write("back", 'plan_mode_reasoning_effort = "high"\npersonality = "friendly"\n'
                   'service_tier = "fast"\n[tui]\nstatus_line = ["model"]\ntheme = "default"')
        selection = self.prepare("front", "back")
        path = self.derived(selection)
        for saved in ('model = "fixture"', 'model_reasoning_effort = "persistent"',
                      'service_tier = "priority"', 'service_tier = "future-tier"\n'
                      'plan_mode_reasoning_effort = "future-effort"\npersonality = "pragmatic"\n'
                      '[tui]\nstatus_line = ["model", "context"]\nterminal_title = ["project"]\n'
                      'vim_mode_default = true'):
            with self.subTest(saved=saved):
                path.write_text(saved)
                require_profiles(selection)
                self.assertEqual(self.prepare("front", "back"), selection)
                self.assertEqual(path.read_text(), saved)

    def test_invalid_preferences_report_fields_without_values(self):
        self.write("front", 'model = "fixture"')
        self.write("back", 'service_tier = "fast"')
        selection = self.prepare("front", "back")
        for field, value in (("plan_mode_reasoning_effort", '""'), ("personality", '"invalid"'),
                             ("tui.vim_mode_default", "1"), ("tui.status_line", '["secret", 1]'),
                             ("tui.terminal_title", '[""]'), ("model", '"bad name"')):
            with self.subTest(field=field):
                self.derived(selection).write_text(f"{field} = {value}")
                with self.assertRaises(PluginError) as failure:
                    require_profiles(selection)
                self.assertIn(field, str(failure.exception))
                self.assertNotIn(value, str(failure.exception))

    def test_saved_skill_change_requires_confirmation_and_preserves_the_original(self):
        self.write("front", 'skills.config = [{name = "example", enabled = true}]')
        self.write("back", 'model = "fixture"')
        saved = self.prepare("front", "back")
        path = self.derived(saved)
        original = path.read_text()
        edited = original.replace("true", "false") + 'service_tier = "priority"\n'
        path.write_text(edited)
        selection = Selection("resume", "feature")
        picker = WorkstreamSelector(confirm_reader=lambda _: "n")
        self.assertEqual(picker.prepare_codex_launch(selection, "codex", self.home, saved).action, "cancel")
        self.assertEqual(list(self.home.glob("herdr-ai-memory-*.config.toml")), [path])
        prompts = []
        picker = WorkstreamSelector(confirm_reader=lambda prompt: prompts.append(prompt) or "y")
        with patch("herdr_ai_memory.codex_profiles.subprocess.run", return_value=Mock(returncode=0)) as run:
            recovered = picker.prepare_codex_launch(selection, "codex", self.home, saved).codex_profiles
        self.assertIn("skills.config", prompts[0])
        self.assertIn(recovered.identifier, run.call_args.args[0])
        self.assertEqual(recovered.names, saved.names)
        self.assertEqual(tomllib.loads(self.derived(recovered).read_text()), tomllib.loads(original))
        self.assertEqual(path.read_text(), edited)
        with self.derived(recovered).open("a") as handle:
            handle.write('service_tier = "future"\n')
        require_profiles(recovered)
        with self.assertRaises(PluginError):
            require_profiles(saved)

    def test_reselecting_an_edited_composition_can_restore_plugins(self):
        self.write("front", 'plugins."example@local".enabled = true')
        self.write("back", 'model = "fixture"')
        saved = self.prepare("front", "back")
        path = self.derived(saved)
        path.write_text(path.read_text().replace("true", "false"))
        enter = Mock(return_value=subprocess.CompletedProcess(["fzf"], 0, "enter\nfront\t[x] front\n", ""))
        with patch("herdr_ai_memory.codex_profiles.subprocess.run", return_value=Mock(returncode=0)):
            result = choose_codex_profiles(self.home, self.home, saved, enter, confirm_reader=lambda _: "y")
        self.assertNotEqual(result.identifier, saved.identifier)
        self.assertIn("true", self.derived(result).read_text())
        self.assertIn("false", path.read_text())

    def test_preference_and_skill_changes_cannot_mask_sensitive_changes(self):
        self.write("front", 'skills.config = [{name = "example", enabled = true}]')
        self.write("back", 'mcp_servers.private.command = "secret"')
        saved = self.prepare("front", "back")
        path = self.derived(saved)
        edited = path.read_text().replace("true", "false") + 'service_tier = "priority"\n'
        reader = Mock(return_value="y")
        for field, text in (("mcp_servers", edited.replace("secret", "other")),
                            ("hooks", edited + "hooks.SessionStart = []"),
                            ("sandbox_mode", edited + 'sandbox_mode = "danger-full-access"'),
                            ("approval_policy", edited + 'approval_policy = "never"')):
            with self.subTest(field=field):
                path.write_text(text)
                with self.assertRaises(PluginError) as failure:
                    interactive_profiles(saved, self.home, reader)
                reader.assert_not_called()
                self.assertIn(field, str(failure.exception))
                self.assertNotIn("private", str(failure.exception))
                self.assertNotIn("secret", str(failure.exception))
                self.assertEqual(path.read_text(), text)

    def test_recovery_rechecks_for_other_changes_during_confirmation(self):
        self.write("front", 'plugins."example@local".enabled = true')
        self.write("back", 'model = "fixture"')
        saved = self.prepare("front", "back")
        path = self.derived(saved)
        path.write_text(path.read_text().replace("true", "false"))

        def confirm(_):
            path.write_text(path.read_text() + 'approval_policy = "never"')
            return "y"

        with self.assertRaisesRegex(PluginError, "approval_policy"):
            interactive_profiles(saved, self.home, confirm)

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
        self.assertEqual(document["model"], "extra")
        self.assertEqual(document["unicode"], "ação")
        self.assertEqual(document["marker"], date(2026, 11, 30))
        self.assertEqual(document["mcp_servers"]["shared"], {"command": "other", "enabled": True})
        self.assertEqual(set(document["mcp_servers"]), {"shared", "front"})
        self.assertEqual(set(document["plugins"]), {"sds@local", "front@local"})
        self.assertEqual(document["skills"]["config"], [
            {"name": "duplicate", "enabled": True}, {"name": "modern-web-guidance", "enabled": True},
        ])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(list(discover_profiles(self.home)), ["front", "sds"])
        require_profiles(selection)

    def test_conflicts_use_the_first_profile_with_a_value_in_catalog_order(self):
        self.write("REA", '[plugins."rea@local"]\nenabled = true')
        self.write("design", '[mcp_servers.extra]\ncommand = "relative-a"')
        self.write("work", '[mcp_servers.extra]\ncommand = "relative-b"')
        selection = self.prepare("work", "REA", "design")
        self.assertEqual(selection, self.prepare("design", "work", "REA"))
        self.assertEqual(selection.names, ("design", "REA", "work"))
        merged = tomllib.loads(self.derived(selection).read_text())
        self.assertEqual(merged["mcp_servers"]["extra"]["command"], "relative-a")

    def test_competing_mcp_transports_keep_the_first_transport_in_catalog_order(self):
        self.write("design", '[mcp_servers.penpot]\ncommand = "./penpot"')
        self.write("REA", '[mcp_servers.penpot]\nurl = "http://localhost"')
        selection = self.prepare("REA", "design")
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
        path.write_text("")
        with self.assertRaises(PluginError):
            require_profiles(selection)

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

    def test_codex_can_save_a_theme_without_invalidating_the_composition(self):
        self.write("sds", '[tui]\ntheme = "default"\nanimations = true')
        self.write("front", 'model_reasoning_effort = "low"')
        selection = self.prepare("sds", "front")
        path = self.derived(selection)
        saved = path.read_text().replace('"default"', '"coldark-cold"')
        path.write_text(saved)

        require_profiles(selection)
        self.assertEqual(self.prepare("sds", "front"), selection)
        self.assertEqual(path.read_text(), saved)

        for invalid in (saved.replace('"coldark-cold"', 'false'), saved.replace('true', 'false')):
            with self.subTest(invalid=invalid):
                path.write_text(invalid)
                with self.assertRaises(PluginError) as failure:
                    require_profiles(selection)
                self.assertEqual(failure.exception.code, "codex_profile_selection_unavailable")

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

    def test_codex_trust_decisions_keep_the_saved_composition_reusable(self):
        self.write("back", '[mcp_servers.local]\nenabled = true')
        (self.home / "config.toml").write_text('[mcp_servers.local]\ncommand = "fixture"')
        selection = self.prepare("back")
        path = self.derived(selection)
        saved = path.read_text() + (
            '\n[projects."/fixture/repo"]\ntrust_level = "trusted"\n'
            '[hooks.state."/fixture/hooks.json:session_start:0:0"]\n'
            f'trusted_hash = "sha256:{"a" * 64}"\n'
        )
        path.write_text(saved)

        require_profiles(selection)
        self.assertEqual(self.prepare("back"), selection)
        self.assertEqual(path.read_text(), saved)

    def test_trust_decisions_do_not_hide_other_profile_changes(self):
        self.write("back", 'model = "fixture"')
        self.write("front", '[projects."/fixture/repo"]\ntrust_level = "untrusted"')
        selection = self.prepare("back", "front")
        path = self.derived(selection)
        original = path.read_text()
        changes = {
            "changed configured trust": original.replace('"untrusted"', '"trusted"'),
            "inline hook definition": original + '\n[hooks]\nSessionStart = []\n',
            "invalid hook state": original + '\n[hooks.state.fixture]\ntrusted_hash = "invalid"\n',
            "extra project setting": original.replace('"untrusted"', '"untrusted", "extra" = true'),
        }
        for scenario, changed in changes.items():
            with self.subTest(scenario=scenario):
                path.write_text(changed)
                with self.assertRaises(PluginError):
                    require_profiles(selection)
                self.assertEqual(path.read_text(), changed)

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
        with self.subTest("a notice for an unrelated model"):
            path.write_text(updated + '\n[notice.model_migrations]\nunrelated-model = "new-model"\n')
            with self.assertRaises(PluginError):
                require_profiles(selection)
        with self.subTest("a valid migration alongside another change"):
            path.write_text(updated.replace('"enabled" = true', '"enabled" = false')
                            + '\n[notice.model_migrations]\nold-model = "new-model"\n')
            with self.assertRaises(PluginError):
                require_profiles(selection)

    def test_selector_uses_vim_navigation_and_space_then_applies_profiles_on_enter(self):
        self.write("sds", 'model = "sds"')
        self.write("front", 'model = "front"')
        self.write("back", 'model = "back"')
        answers = iter((("space", "sds"), ("space", "back"), ("space", "front"),
                        ("space", "back"), ("enter", "sds")))

        def run_fzf(arguments, input, **options):
            self.assertIn("--disabled", arguments)
            self.assertIn("--expect=space,enter", arguments)
            self.assertTrue(any(argument.startswith("--bind=j:down,k:up") for argument in arguments))
            key, name = next(answers)
            row = next(line for line in input.splitlines() if line.split("\t")[0] == name)
            return subprocess.CompletedProcess(arguments, 0, f"{key}\n{row}\n", "")

        with patch("herdr_ai_memory.codex_profiles.validate_profiles"):
            result = choose_codex_profiles(self.home, self.home, executor=run_fzf)
        self.assertEqual(result.names, ("front", "sds"))
        self.assertEqual(tomllib.loads(self.derived(result).read_text())["model"], "front")

    def test_selector_keeps_a_saved_order_when_the_same_profiles_have_the_same_settings(self):
        self.write("sds", 'model = "sds"')
        self.write("front", 'model_reasoning_effort = "high"')
        prepared = self.prepare("sds", "front")
        saved = CodexProfiles(("sds", "front"), prepared.identifier, prepared.digest, prepared.home)
        enter = Mock(return_value=subprocess.CompletedProcess(["fzf"], 0, "enter\nfront\t[x] front\n", ""))

        with patch("herdr_ai_memory.codex_profiles.validate_profiles"):
            result = choose_codex_profiles(self.home, self.home, current=saved, executor=enter)

        self.assertEqual(result, saved)

    def test_selector_enter_without_marks_chooses_default_and_escape_cancels(self):
        self.write("REA", 'model = "rea"')
        enter = Mock(return_value=subprocess.CompletedProcess(["fzf"], 0, "enter\nREA\t[ ] REA\n", ""))
        escape = Mock(return_value=subprocess.CompletedProcess(["fzf"], 130, "", ""))
        self.assertFalse(choose_codex_profiles(self.home, self.home, executor=enter).names)
        self.assertIsNone(choose_codex_profiles(self.home, self.home, executor=escape))
