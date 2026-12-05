"""Verify native Codex profile selection, same-session edit, and Fresh."""

import hashlib
import json
import subprocess
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from e2e.config import ROOT
from e2e.registry import scenario
from e2e.sandbox import E2EFailure, Sandbox, require
from e2e.scenarios.codex import (
    GitContextModel,
    install_recorded_hook,
    memory_request,
    real_codex,
)
from e2e.support import (
    LaunchFixture,
    launch_registry_rows,
    picker_env,
    plugin_logs,
    prepare_launch_sandbox,
    wait_wrapper_argv,
)
from e2e.terminal import TerminalClient

FRONT_SKILLS = ("modern-web-guidance", "impeccable", "frontend-qa-debugger", "performance-fix-cls")
PROMPTS = ("Check the SDS profile.", "Check the composed profiles.", "Check Fresh.", "Check restore.")


@scenario("codex-profiles")
def scenario_codex_profiles(sandbox: Sandbox) -> None:
    """Select, edit, resume and Fresh with real Codex in the primary checkout."""
    _run_scenario(sandbox, linked=False)


@scenario("codex-profiles-worktree")
def scenario_codex_profiles_worktree(sandbox: Sandbox) -> None:
    """Select, edit, resume and Fresh with real Codex in a linked worktree."""
    _run_scenario(sandbox, linked=True)


def _run_scenario(sandbox: Sandbox, *, linked: bool) -> None:
    executable = real_codex(sandbox)
    herdr_config = Path(sandbox.env["XDG_CONFIG_HOME"]) / "herdr" / "config.toml"
    herdr_config.parent.mkdir(parents=True)
    herdr_config.write_text('[ui]\npane_title_tokens = ["agent", "$ai_memory_workstream", "$codex_profiles"]\n')
    fixture = prepare_launch_sandbox(sandbox)
    (sandbox.bin / "codex").unlink()
    (sandbox.bin / "codex").symlink_to(executable)
    checkout = sandbox.repo
    if linked:
        checkout = sandbox.home / ".herdr" / "worktrees" / sandbox.repo.name / "profile-pilot"
    with ThreadingHTTPServer(("127.0.0.1", 0), GitContextModel) as model:
        model.prompts, model.contexts, model.turns = PROMPTS, {}, {}
        worker = Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            evidence = install_recorded_hook(sandbox, executable, repo_root=True,
                                             base_url=f"http://127.0.0.1:{model.server_port}")
            home = sandbox.home / ".codex"
            _install_profiles(sandbox, home, checkout)
            _exercise_profiles(sandbox, fixture, checkout, home, evidence, model, linked)
        finally:
            model.shutdown()
            worker.join()


def _install_profiles(sandbox, home, checkout):
    config = home / "config.toml"
    with config.open("a") as handle:
        handle.write("\n[features]\nmcp_lazy_stdio_startup = false\n")
        for root in {sandbox.repo, checkout}:
            handle.write(f'\n[projects.{json.dumps(str(root))}]\ntrust_level = "trusted"\n')
        for index, name in enumerate(FRONT_SKILLS):
            skill = sandbox.home / ".agents" / "skills" / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Fixture for {name}.\n---\n"
                                          f"Use the fixture instructions for {name}.\n")
            if index >= 2:
                (skill / "agents").mkdir()
                (skill / "agents" / "openai.yaml").write_text("policy:\n  allow_implicit_invocation: false\n")
            handle.write(f'\n[[skills.config]]\nname = "{name}"\nenabled = false\n')
    (home / "front.config.toml").write_text("".join(
        f'[[skills.config]]\nname = "{name}"\nenabled = true\n' for name in FRONT_SKILLS
    ))
    # Install a local test plugin with a harmless SDS MCP capability, then
    # enable it only through the installed SDS profile.
    market = sandbox.root / "market"
    plugin = market / "sds"
    manifest = plugin / ".codex-plugin"
    manifest.mkdir(parents=True)
    (manifest / "plugin.json").write_text(json.dumps({
        "name": "sds", "version": "1.0.0", "description": "SDS profile fixture", "mcpServers": "./.mcp.json",
    }))
    server = sandbox.root / "sds-fixture.py"
    server.write_text("""import json
import sys
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        result = {
            "protocolVersion": request["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "sds-fixture", "version": "1"},
        }
    elif method == "tools/list":
        result = {"tools": [{
            "name": "sds_check", "description": "Confirm the local SDS fixture is available.",
            "inputSchema": {"type": "object", "properties": {}},
        }]}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
""")
    (plugin / ".mcp.json").write_text(json.dumps({
        "mcpServers": {"sds": {"command": sys.executable, "args": [str(server)]}},
    }))
    catalog = market / ".agents" / "plugins"
    catalog.mkdir(parents=True)
    (catalog / "marketplace.json").write_text(json.dumps({
        "name": "profile-fixture", "plugins": [{
            "name": "sds", "source": {"source": "local", "path": "./sds"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        }],
    }))
    sandbox.run(["codex", "plugin", "marketplace", "add", market], cwd=sandbox.repo)
    sandbox.run(["codex", "plugin", "add", "sds@profile-fixture"], cwd=sandbox.repo)
    installed = config.read_text()
    marker = '[plugins."sds@profile-fixture"]\nenabled = true'
    require(marker in installed, "Codex did not enable the local SDS plugin on installation")
    config.write_text(installed.replace(marker, marker.replace("true", "false")))
    (home / "sds.config.toml").write_text(marker + "\n")


def _exercise_profiles(sandbox, fixture, checkout, home, evidence, model, linked):
    picker = [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-picker")]
    name = "profile-pilot"
    keys = "w,enter,space,enter" if linked else "enter,space,enter"
    picks = "__new__,__new__,sds,sds" if linked else "__new__,sds,sds"
    sandbox.run(picker, cwd=sandbox.repo, env=picker_env(
        sandbox, fixture, E2E_FZF_PICKS=picks, E2E_FZF_KEYS=keys,
        E2E_FZF_KEY_FILE=str(sandbox.root / "launch-profile-keys"),
    ), input=f"{name}\n" + ("\n" if linked else ""), timeout=30)
    initial = launch_registry_rows(sandbox, fixture, name)[0]
    require(initial["checkout_root"] == str(checkout), "picker launched in the wrong checkout")
    require(initial["codex_profiles"]["names"] == ["sds"], "picker did not save the selected SDS profile")
    pane, workspace = initial["pane_id"], initial["workspace_id"]
    target = LaunchFixture(fixture.config_dir, workspace, fixture.tab_id, pane)
    initial_argv = wait_wrapper_argv(sandbox, "--new", name, "-p", "sds", workstream_name=name)
    require(("--no-daemon" in initial_argv) == linked, "incorrect Codex daemon flag")
    _assert_label(sandbox, workspace, pane, name, "sds")
    before = _run_turn(sandbox, pane, checkout, evidence, model, PROMPTS[0], 0)
    _assert_sds_mcp(sandbox, checkout, "sds")
    _assert_capabilities(model, PROMPTS[0], front=False)
    _assert_checkout(sandbox, pane, checkout)

    palette = [sys.executable, str(ROOT / "scripts" / "herdr-ai-memory-palette")]
    env = picker_env(sandbox, target, HERDR_AI_MEMORY_SOURCE_CWD=str(checkout),
                     E2E_FZF_PICKS="edit-codex-profiles,front,front",
                     E2E_FZF_KEYS="enter,space,enter",
                     E2E_FZF_KEY_FILE=str(sandbox.root / "edit-profile-keys"))
    edit = subprocess.Popen(palette, cwd=checkout, env={**sandbox.env, **env},
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        output, errors = edit.communicate("y\n", timeout=45)
    except subprocess.TimeoutExpired:
        edit.kill()
        edit.communicate()
        raise
    require(edit.returncode == 0, f"profile edit failed: {output} {errors}")
    edited = launch_registry_rows(sandbox, fixture, name)[0]
    composition = edited["codex_profiles"]["identifier"]
    require(edited["codex_profiles"]["names"] == ["front", "sds"] and edited["pane_id"] == pane,
            f"profile edit lost selection or moved the pane: {edited!r}")
    edit_argv = wait_wrapper_argv(sandbox, "--workstream", name, "resume", before["session"], "-p", composition,
                                 workstream_name=name)
    require(("--no-daemon" in edit_argv) == linked, "incorrect Codex daemon flag after editing")
    _assert_label(sandbox, workspace, pane, name, "front + sds")
    _assert_sds_mcp(sandbox, checkout, composition)
    _assert_border(sandbox, checkout, workspace, name)
    resumed = _run_turn(sandbox, pane, checkout, evidence, model, PROMPTS[1], 1)
    _assert_capabilities(model, PROMPTS[1], front=True)
    require(resumed["session"] == before["session"], "profile edit changed the native conversation")
    _assert_explicit_skill_menu(sandbox, pane)
    _assert_checkout(sandbox, pane, checkout)

    sandbox.run(palette, cwd=checkout, env=picker_env(
        sandbox, target, HERDR_AI_MEMORY_SOURCE_CWD=str(checkout), E2E_FZF_PICK="restart-fresh-confirm",
    ), input="y\n", timeout=45)
    fresh = _run_turn(sandbox, pane, checkout, evidence, model, PROMPTS[2], 2)
    _assert_capabilities(model, PROMPTS[2], front=True)
    wait_wrapper_argv(sandbox, "--workstream", name, "--fresh", "-p", composition, workstream_name=name)
    require(fresh["session"] != resumed["session"], "Fresh reused the previous native conversation")
    require(launch_registry_rows(sandbox, fixture, name)[0]["codex_profiles"] == edited["codex_profiles"],
            "Fresh changed the selection")
    _assert_label(sandbox, workspace, pane, name, "front + sds")
    _assert_checkout(sandbox, pane, checkout)
    _submit(sandbox, pane, "/exit", "/exit")
    sandbox.wait_until("Fresh run finished", lambda: memory_request(
        sandbox, f"/workstream/runs/{fresh['supplied_run']}",
    )["state"] != "active")
    sandbox.run(["herdr", "server", "stop"], timeout=30)
    sandbox.wait_until("Herdr stopped", lambda: "not running" in sandbox.run(
        ["herdr", "status", "server"], check=False,
    ).stdout)
    sandbox.start_herdr()
    try:
        wait_wrapper_argv(sandbox, "--workstream", name, "-p", composition, timeout=15, workstream_name=name)
    except E2EFailure as error:
        raise E2EFailure(f"{error}\nHerdr plugin logs: {plugin_logs(sandbox)!r}") from error
    restored = _run_turn(sandbox, pane, checkout, evidence, model, PROMPTS[3], 3)
    require(restored["session"] == fresh["session"], "restore changed the Fresh conversation")
    _assert_label(sandbox, workspace, pane, name, "front + sds")

    sandbox.run(palette, cwd=checkout, env=picker_env(
        sandbox, target, HERDR_AI_MEMORY_SOURCE_CWD=str(checkout),
        E2E_FZF_PICKS="switch-agent-confirm,claude", E2E_FZF_KEYS="enter,enter",
        E2E_FZF_KEY_FILE=str(sandbox.root / "profile-switch-agent-keys"),
    ), input="y\n", timeout=45)
    wait_wrapper_argv(sandbox, "--workstream", name, "claude", workstream_name=name)
    _assert_label(sandbox, workspace, pane, name, None)
    if not linked:
        _switch_profiled_workstreams(sandbox, palette, target, checkout, name, composition)
    print(f"codex profiles: SDS and frontend selection survived edit, Fresh and restore in {checkout}")


def _switch_profiled_workstreams(sandbox, palette, target, checkout, source, composition):
    other = "profile-other"
    sandbox.run(palette, cwd=checkout, env=picker_env(
        sandbox, target, HERDR_AI_MEMORY_SOURCE_CWD=str(checkout),
        E2E_FZF_PICKS="switch-workstream,__new__,codex,__new__,sds,sds",
        E2E_FZF_KEYS="enter,a,enter,enter,space,enter",
        E2E_FZF_KEY_FILE=str(sandbox.root / "profile-other-keys"),
    ), input=f"{other}\ny\n", timeout=45)
    wait_wrapper_argv(sandbox, "--new", other, "-p", "sds", workstream_name=other)
    _assert_label(sandbox, target.workspace_id, target.pane_id, other, "sds")
    _wait_output(sandbox, target.pane_id, "›")

    keys = sandbox.root / "profile-back-keys"
    sandbox.run(palette, cwd=checkout, env=picker_env(
        sandbox, target, HERDR_AI_MEMORY_SOURCE_CWD=str(checkout),
        E2E_FZF_PICKS=f"switch-workstream,{source}", E2E_FZF_KEYS="enter,enter",
        E2E_FZF_KEY_FILE=str(keys),
    ), input="y\n", timeout=45)
    require(keys.read_text() == "2", "switching back prompted for the saved profiles again")
    wait_wrapper_argv(sandbox, "--workstream", source, "-p", composition, workstream_name=source)
    _assert_label(sandbox, target.workspace_id, target.pane_id, source, "front + sds")


def _assert_capabilities(model, prompt, *, front):
    messages = model.turns[prompt]
    for name in FRONT_SKILLS[:2]:
        require(any(f"Fixture for {name}." in text for text in messages) == front,
                f"implicit skill {name} did not follow the profile selection")
    for name in FRONT_SKILLS[2:]:
        require(not any(f"Fixture for {name}." in text for text in messages),
                f"skill {name} appeared in the implicit catalog")


def _assert_sds_mcp(sandbox, checkout, profile):
    result = sandbox.run_json(["codex", "-p", profile, "mcp", "list", "--json"], cwd=checkout)
    require(any(server["name"] == "sds" and server["enabled"] for server in result),
            "the installed SDS plugin did not expose its MCP server")


def _assert_explicit_skill_menu(sandbox, pane):
    for name in FRONT_SKILLS[2:]:
        # Type only part of the name. The full name must be a completion from
        # Codex's skill picker and cannot come from the input echo.
        sandbox.run(["herdr", "pane", "send-text", pane, "$" + name[:11]])
        try:
            _wait_output(sandbox, pane, name)
        except E2EFailure as error:
            screen = sandbox.run(["herdr", "pane", "read", pane, "--source", "recent-unwrapped"]).stdout
            raise E2EFailure(f"{error}\n{screen}") from error
        sandbox.run(["herdr", "pane", "send-keys", pane, "escape", "ctrl+u"])


def _assert_border(sandbox, checkout, workspace, name):
    sandbox.run(["herdr", "workspace", "focus", workspace])
    terminal = TerminalClient(["herdr", "--session", sandbox.session], checkout, sandbox.env,
                              sandbox.logs / "profile-title.tty", columns=220)
    try:
        sandbox.wait_until("rendered profile border",
                           lambda: terminal.contains(f"codex · {name} · front + sds"), timeout=8)
    finally:
        terminal.close()


def _assert_label(sandbox, workspace, pane, workstream, profiles):
    row = next(row for row in sandbox.list_panes(workspace) if row["pane_id"] == pane)
    tokens = row.get("tokens", {})
    require(tokens.get("ai_memory_workstream") == workstream and tokens.get("codex_profiles") == profiles,
            f"unexpected title tokens: {tokens!r}")


def _run_turn(sandbox, pane, checkout, evidence, model, prompt, after):
    _wait_output(sandbox, pane, "›")
    _submit(sandbox, pane, prompt, prompt)
    try:
        observed = sandbox.wait_until("model cwd", lambda: model.contexts.get(prompt), timeout=12)
    except E2EFailure as error:
        screen = sandbox.run(["herdr", "pane", "read", pane, "--source", "recent-unwrapped"]).stdout
        raise E2EFailure(f"{error}\n{screen}") from error
    require(observed == str(checkout), "model received a different checkout")
    _wait_output(sandbox, pane, "Git context received.")

    def read_hook():
        if evidence.exists():
            rows = evidence.read_text().splitlines()
            if len(rows) > after:
                return json.loads(rows[-1])
        return None

    hook = sandbox.wait_until("Codex SessionStart", read_hook, timeout=10)
    require(hook["cwd"] == str(checkout) and hook["supplied_run"], "Codex hook lost the managed checkout")
    status = memory_request(sandbox, f"/workstream/runs/{hook['supplied_run']}")
    require(status["context_delivered"] and status["native_session_id"] == hook["session"],
            "AI Memory did not deliver context and link the native session")
    return hook


def _assert_checkout(sandbox, pane, checkout):
    # A short hash fits inside either agent split.
    expected = hashlib.sha256(f"{checkout}\n".encode()).hexdigest()[:12]
    _submit(sandbox, pane, "!git rev-parse --show-toplevel | sha256sum | cut -c1-12", "git")
    _wait_output(sandbox, pane, expected, source="recent-unwrapped")


def _submit(sandbox, pane, text, visible):
    sandbox.run(["herdr", "pane", "send-text", pane, text])
    _wait_output(sandbox, pane, visible)
    sandbox.run(["herdr", "pane", "send-keys", pane, "right", "enter"])


def _wait_output(sandbox, pane, text, *, source="visible"):
    sandbox.run(["herdr", "pane", "wait-output", pane, "--source", source,
                 "--match", text, "--timeout", "12000"])
