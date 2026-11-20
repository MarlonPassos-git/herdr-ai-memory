"""Bootstrap, concurrent attach, and cold restore in real calling terminals."""

import json
from pathlib import Path
import shlex
import sqlite3
import sys

from e2e.config import PLUGIN_ID, ROOT
from e2e.registry import scenario
from e2e.sandbox import Sandbox, require
from e2e.support import _run_with_state, plugin_logs, wait_wrapper_argv
from e2e.terminal import TerminalClient

sys.path.insert(0, str(ROOT / "src"))
from herdr_ai_memory.sessions import automatic_session_name


def prepare_terminal(sandbox: Sandbox) -> Path:
    herdr_config = sandbox.home / ".config" / "herdr" / "config.toml"
    herdr_config.parent.mkdir(parents=True, exist_ok=True)
    herdr_config.write_text("onboarding = false\n", encoding="utf-8")
    sandbox.start_ai_memory()
    sandbox.init_repo()
    sandbox.run(["herdr", "plugin", "link", str(ROOT)])
    config_dir = Path(sandbox.run(["herdr", "plugin", "config-dir", PLUGIN_ID]).stdout.strip())
    (config_dir / "config.toml").write_text(f'database_path = "{sandbox.database_path()}"\n', encoding="utf-8")
    sandbox.run(["ai-memory", "run", "--new", "smoke", "--executable", str(sandbox.bin / "codex"), "codex"],
                cwd=sandbox.repo, env={"E2E_HARNESS_MODE": "exit"}, timeout=120)
    sandbox.session = 'default'
    sandbox.env["HERDR_SESSION"] = sandbox.session
    return config_dir


def open_terminal(sandbox: Sandbox, label: str, *, cwd=None, agent="codex", gate=None,
                  session=None, new_session=None) -> TerminalClient:
    environment = {key: value for key, value in sandbox.env.items()
                   if key not in {"HERDR_ENV", "HERDR_PANE_ID", "HERDR_WORKSPACE_ID", "HERDR_TAB_ID"}}
    # Deliberately poison both inherited selectors. The bootstrap must choose
    # its checkout, never an unrelated session's socket or name.
    environment.update(HERDR_SESSION="unrelated", HERDR_SOCKET_PATH=str(sandbox.root / "wrong.sock"),
                       E2E_FZF_PICK="smoke", E2E_FZF_CALL_LOG=str(sandbox.root / "fzf-calls"))
    if gate:
        environment["E2E_FZF_GATE"] = str(gate)
    arguments = [sys.executable, str(ROOT / "bin" / "herdr-ai-memory"), "--agent", agent]
    if session:
        arguments.extend(['--session', session])
    if new_session:
        arguments.extend(['--new-session', new_session])
    return TerminalClient(arguments,
                          cwd or sandbox.repo, environment, sandbox.logs / f"{label}.log")


def record_for(sandbox: Sandbox, config_dir: Path) -> dict | None:
    path = config_dir / "launches.json"
    if not path.exists():
        return None
    return next((row for row in json.loads(path.read_text()) if row["checkout_root"] == str(sandbox.repo)), None)


def run_identity(sandbox: Sandbox, name: str = "smoke", checkout: Path | None = None) -> tuple:
    connection = sqlite3.connect(f"file:{sandbox.database_path()}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            "SELECT r.id, r.lease_owner, r.state FROM managed_runs r "
            "JOIN workstreams w ON w.id = r.workstream_id WHERE w.name = ? AND w.cwd = ? ORDER BY r.started_at",
            (name, str(checkout or sandbox.repo)),
        ).fetchall()
        active = [row for row in rows if row[2] == "active"]
        require(len(active) == 1, f"expected one active managed run: {rows!r}")
        identity = active[0][0].hex() if isinstance(active[0][0], bytes) else active[0][0]
        return identity, active[0][1], len(rows)
    finally:
        connection.close()


@scenario("terminal-reconnect")
def scenario_terminal_reconnect(sandbox: Sandbox) -> None:
    """Bootstrap in a PTY, attach concurrently, detach, and reconnect without another run."""
    config_dir = prepare_terminal(sandbox)
    gate = sandbox.root / "picker-gate"
    clients = []
    try:
        first = open_terminal(sandbox, "terminal-first", gate=gate)
        clients.append(first)
        sandbox.wait_until("initial picker UI in the calling PTY",
                           lambda: first.contains("AI Memory"), timeout=60)
        second = open_terminal(sandbox, "terminal-concurrent", gate=gate)
        clients.append(second)
        sandbox.wait_until("concurrent terminal attach", lambda: second.contains("AI Memory"), timeout=60)
        gate.touch()
        record = sandbox.wait_until("session-scoped launch record", lambda: record_for(sandbox, config_dir), timeout=60)
        wait_wrapper_argv(sandbox, "codex")
        before = run_identity(sandbox)
        panes = sandbox.list_panes(record["workspace_id"])
        require(len(panes) == 3, f"expected three layout panes: {panes!r}")
        require(record["herdr_session"] == str(sandbox.socket_path()), f"wrong session provenance: {record!r}")
        picker_calls = (sandbox.root / "fzf-calls").read_text().splitlines()
        require(len(picker_calls) == 1, f"expected exactly one initial picker: {picker_calls!r}")
        first.detach()
        second.detach()
        require(run_identity(sandbox) == before, "detach changed the managed run")
        subdir = sandbox.repo / "nested"
        subdir.mkdir()
        third = open_terminal(sandbox, "terminal-reconnect", cwd=subdir, agent="claude")
        clients.append(third)
        sandbox.wait_until("reconnected UI", lambda: third.contains("smoke"), timeout=60)
        require(run_identity(sandbox) == before, "reconnection relaunched or switched the agent")
        require({pane["pane_id"] for pane in sandbox.list_panes(record["workspace_id"])}
                == {pane["pane_id"] for pane in panes}, "reconnection changed layout/panes")
        third.close()
        require(run_identity(sandbox) == before, "terminal close ended the managed run")
        print(f"terminal-reconnect: one picker, three panes, stable run/PID/count {before!r}; detach and HUP preserved work")
    finally:
        for client in clients:
            client.close()


@scenario("terminal-restore")
def scenario_terminal_restore(sandbox: Sandbox) -> None:
    """Restart the default server and prove its real startup hook restores the run."""
    config_dir = prepare_terminal(sandbox)
    clients = []
    try:
        first = open_terminal(sandbox, "terminal-cold-first")
        clients.append(first)
        record = sandbox.wait_until("initial managed launch", lambda: record_for(sandbox, config_dir), timeout=60)
        wait_wrapper_argv(sandbox, "codex")
        before = run_identity(sandbox)
        first.detach()
        sandbox.run(["herdr", "server", "stop"], timeout=30)
        sandbox.wait_until("default server stop", lambda: "not running" in sandbox.run(
            ["herdr", "status", "server"], check=False).stdout)
        second = open_terminal(sandbox, "terminal-cold-restored", agent="claude")
        clients.append(second)
        wait_wrapper_argv(sandbox, "codex")
        after = sandbox.wait_until("new restored run identity", lambda: run_identity(sandbox)
                                   if run_identity(sandbox)[0] != before[0] else None, timeout=60)
        require(after[2] == before[2] + 1, f"expected exactly one restored run: {before!r} -> {after!r}")
        require(record_for(sandbox, config_dir) == record, "cold restart changed session/pane ownership")
        require(len(sandbox.list_panes(record["workspace_id"])) == 3, "cold restore duplicated layout")
        startup = [row for row in plugin_logs(sandbox) if row.get("event") == "startup"]
        require(any(row.get("status") == "succeeded" for row in startup), f"startup hook was not proved: {startup!r}")
        require(not any(row.get("status") == "failed" for row in startup), f"startup failed: {startup!r}")
        editor = sandbox.run_json(["herdr", "pane", "process-info", "--pane", record["editor_pane_id"]])["result"]["process_info"]
        require(any(row.get("name") == "nvim" for row in editor.get("foreground_processes", [])),
                f"editor was not restored: {editor!r}")
        second.detach()
        print(f"terminal-restore: real startup hook restored editor and one Codex run {before!r} -> {after!r}")
    finally:
        for client in clients:
            client.close()


@scenario("terminal-shared-session")
def scenario_terminal_shared_session(sandbox: Sandbox) -> None:
    """Open another checkout in the running server without creating a session."""
    config_dir = prepare_terminal(sandbox)
    original = sandbox.repo
    clients = []
    try:
        first = open_terminal(sandbox, "shared-first")
        clients.append(first)
        first_record = sandbox.wait_until("first checkout launch", lambda: record_for(sandbox, config_dir))
        wait_wrapper_argv(sandbox, "codex")
        before = run_identity(sandbox)
        first.detach()
        sandbox.repo = sandbox.root / "second-repo"
        sandbox.repo.mkdir()
        sandbox.init_repo()
        sandbox.run(["ai-memory", "run", "--new", "smoke", "--executable", str(sandbox.bin / "codex"), "codex"],
                    cwd=sandbox.repo, env={"E2E_HARNESS_MODE": "exit"}, timeout=120)
        second = open_terminal(sandbox, "shared-second")
        clients.append(second)
        second_record = sandbox.wait_until("second checkout launch", lambda: record_for(sandbox, config_dir))
        sandbox.wait_until("second checkout run", lambda: run_identity(sandbox))
        require(second_record["herdr_session"] == first_record["herdr_session"], "another checkout created a session")
        require(second_record["workspace_id"] != first_record["workspace_id"], "another checkout reused the first workspace")
        require(run_identity(sandbox, checkout=original) == before, "another checkout changed the first run")
        sessions = sandbox.run_json(["herdr", "session", "list", "--json"])["sessions"]
        require(len([row for row in sessions if row["running"]]) == 1, f"expected one running server: {sessions!r}")
        second.detach()
        print("terminal-shared-session: two checkouts reused one server with separate workspaces and stable first run")
    finally:
        for client in clients:
            client.close()


@scenario("terminal-manual")
def scenario_terminal_manual(sandbox: Sandbox) -> None:
    """Certify a live legacy launch from a manual session, reconnect by alias, and cold restore."""
    manual_session = sandbox.session
    config_dir = prepare_terminal(sandbox)
    sandbox.session = manual_session
    sandbox.env.update(HERDR_SESSION=manual_session, E2E_FZF_PICK="smoke")
    sandbox.start_herdr()
    nested = sandbox.repo / "nested"
    nested.mkdir()
    response = sandbox.run_json(["herdr", "workspace", "create", "--cwd", str(nested),
                                 "--label", "manual", "--no-focus"])["result"]
    pane_id = response["root_pane"]["pane_id"]
    launcher = shlex.join([sys.executable, str(ROOT / "bin" / "herdr-ai-memory"), "--agent", "codex"])
    sandbox.run(["herdr", "pane", "run", pane_id, launcher])
    record = sandbox.wait_until("in-pane manual launch", lambda: record_for(sandbox, config_dir), timeout=60)
    wait_wrapper_argv(sandbox, "codex")
    before = run_identity(sandbox)
    panes = sandbox.list_panes(record["workspace_id"])
    require(all(Path(row["cwd"]) == sandbox.repo for row in panes),
            f"manual subdirectory launch did not normalize pane CWDs: {panes!r}")
    # Exercise migration of the old plugin-owned schema against live processes.
    legacy = {key: value for key, value in record.items() if key != "herdr_session"}
    (config_dir / "launches.json").write_text(json.dumps([legacy]), encoding="utf-8")
    alias = sandbox.root / "alias"
    alias.symlink_to(sandbox.repo, target_is_directory=True)
    clients = []
    try:
        client = open_terminal(sandbox, "manual-reconnected", cwd=alias / "nested", agent="claude")
        clients.append(client)
        sandbox.wait_until("manual session UI", lambda: client.contains("smoke"), timeout=60)
        require(record_for(sandbox, config_dir) == record, "legacy migration changed launch ownership")
        require(run_identity(sandbox) == before, "manual reconnect changed the managed run")
        sessions = sandbox.run_json(["herdr", "session", "list", "--json"])["sessions"]
        require([row["name"] for row in sessions if row["running"]] == [manual_session],
                f"manual reconnect spawned another server: {sessions!r}")
        client.detach()
        sandbox.run(["herdr", "server", "stop"], timeout=30)
        sandbox.wait_until("manual server stop", lambda: "not running" in sandbox.run(
            ["herdr", "status", "server"], check=False).stdout)
        restored = open_terminal(sandbox, "manual-restored", cwd=nested)
        clients.append(restored)
        after = sandbox.wait_until("manual restored run", lambda: run_identity(sandbox)
                                   if run_identity(sandbox)[0] != before[0] else None, timeout=60)
        require(after[2] == before[2] + 1, "manual cold restore created multiple runs")
        require(any(row.get("event") == "startup" and row.get("status") == "succeeded"
                    for row in plugin_logs(sandbox)), "manual startup hook was not proved")
        restored.detach()
        print("terminal-manual: real in-pane launcher, symlink/subdirectory reconnect, live legacy certification and cold restore kept the manual server")
    finally:
        for client in clients:
            client.close()


@scenario("terminal-lifecycle")
def scenario_terminal_lifecycle(sandbox: Sandbox) -> None:
    """Exercise cancel, Fresh, palette switching, and graceful close in the default session."""
    from e2e.support import LaunchFixture, picker_env
    config_dir = prepare_terminal(sandbox)
    client = open_terminal(sandbox, "terminal-lifecycle")
    try:
        record = sandbox.wait_until("default launch record", lambda: record_for(sandbox, config_dir), timeout=60)
        wait_wrapper_argv(sandbox, "codex")
        before = run_identity(sandbox)
        panes = sandbox.list_panes(record["workspace_id"])
        tab = next(pane["tab_id"] for pane in panes if pane["pane_id"] == record["editor_pane_id"])
        fixture = LaunchFixture(config_dir, record["workspace_id"], tab, record["editor_pane_id"])
        source = picker_env(sandbox, fixture)
        editor_before = sandbox.run_json(["herdr", "pane", "process-info", "--pane", record["editor_pane_id"]])["result"]["process_info"]["foreground_process_group_id"]
        sandbox.run([sys.executable, str(ROOT / "scripts/herdr-ai-memory-restart-fresh-confirm")],
                    cwd=sandbox.repo, env=source, input="n\n")
        require(run_identity(sandbox) == before, "declined Fresh changed the active run")
        result = sandbox.run([sys.executable, str(ROOT / "scripts/herdr-ai-memory-restart-fresh-confirm")],
                             cwd=sandbox.repo, env=source, input="y\n", timeout=180)
        require("Run terminated." in result.stdout, f"Fresh did not terminate first: {result.stdout}")
        wait_wrapper_argv(sandbox, "--fresh", "codex")
        fresh = run_identity(sandbox)
        require(fresh[2] == before[2] + 1, "Fresh created an unexpected number of runs")
        result = sandbox.run([sys.executable, str(ROOT / "scripts/herdr-ai-memory-palette")],
                             cwd=sandbox.repo, env={**source, "E2E_FZF_PICKS": "switch-agent-confirm,claude",
                                                   "E2E_FZF_KEYS": "enter,enter",
                                                   "E2E_FZF_KEY_FILE": str(sandbox.root / "palette-keys")},
                             input="y\n", timeout=180)
        require("Run terminated." in result.stdout, f"palette switch did not terminate first: {result.stdout}")
        wait_wrapper_argv(sandbox, "claude")
        switched = run_identity(sandbox)
        require(switched[2] == fresh[2] + 1, "switch created an unexpected number of runs")
        editor_after = sandbox.run_json(["herdr", "pane", "process-info", "--pane", record["editor_pane_id"]])["result"]["process_info"]["foreground_process_group_id"]
        require(editor_after == editor_before, "Fresh/switch replaced the editor process")
        require({row["pane_id"] for row in sandbox.list_panes(record["workspace_id"])}
                == {row["pane_id"] for row in panes}, "Fresh/switch changed the layout")
        sandbox.run([sys.executable, str(ROOT / "scripts/herdr-ai-memory-close-workspace")],
                    cwd=sandbox.repo, env={"HERDR_ACTIVE_WORKSPACE_ID": record["workspace_id"],
                                          "HERDR_ACTIVE_PANE_CWD": str(sandbox.repo)}, timeout=180)
        require(record_for(sandbox, config_dir) is None, "explicit close preserved the terminated launch")
        require(not _run_with_state(sandbox, "active"), "explicit close left an active lease")
        require(all(row["workspace_id"] != record["workspace_id"] for row in sandbox.run_json(
            ["herdr", "workspace", "list"])["result"]["workspaces"]), "explicit close kept the workspace open")
        print("terminal-lifecycle: cancellation preserved work; Fresh and palette switching reused panes/editor; explicit close finalized the run")
    finally:
        client.close()


@scenario("session-isolation")
def scenario_session_isolation(sandbox: Sandbox) -> None:
    """Keep colliding workspace/pane IDs isolated across real servers, restore, and close hooks."""
    config_dir = prepare_terminal(sandbox)
    original = sandbox.repo
    first_session = sandbox.session
    sessions = [first_session]
    clients = []
    try:
        first = open_terminal(sandbox, "isolation-first")
        clients.append(first)
        first_record = sandbox.wait_until("first session launch", lambda: record_for(sandbox, config_dir), timeout=60)
        wait_wrapper_argv(sandbox, "codex")
        first_identity = run_identity(sandbox)
        first.detach()
        sandbox.repo = sandbox.root / "other" / "repo"
        sandbox.repo.mkdir(parents=True)
        sandbox.init_repo()
        sandbox.run(["ai-memory", "run", "--new", "smoke", "--executable", str(sandbox.bin / "codex"), "codex"],
                    cwd=sandbox.repo, env={"E2E_HARNESS_MODE": "exit"}, timeout=120)
        sandbox.session = automatic_session_name(sandbox.repo)
        sessions.append(sandbox.session)
        sandbox.env["HERDR_SESSION"] = sandbox.session
        second = open_terminal(sandbox, "isolation-second", new_session=sandbox.session)
        clients.append(second)
        second_record = sandbox.wait_until("second session launch", lambda: record_for(sandbox, config_dir), timeout=60)
        sandbox.wait_until("second session active run", lambda: run_identity(sandbox), timeout=60)
        before_second = run_identity(sandbox)
        require(first_record["workspace_id"] == second_record["workspace_id"], "fixture did not collide workspace IDs")
        require(first_record["pane_id"] == second_record["pane_id"], "fixture did not collide pane IDs")
        require(first_record["herdr_session"] != second_record["herdr_session"], "homonymous checkouts shared a server")
        require(run_identity(sandbox, checkout=original) == first_identity, "second bootstrap affected the first run")
        second.detach()
        sandbox.run(["herdr", "server", "stop"], timeout=30)
        sandbox.wait_until("second server stop", lambda: "not running" in sandbox.run(
            ["herdr", "status", "server"], check=False).stdout)
        restored = open_terminal(sandbox, "isolation-restored", session=sandbox.session)
        clients.append(restored)
        after_second = sandbox.wait_until("second session restored run", lambda: run_identity(sandbox)
                                         if run_identity(sandbox)[0] != before_second[0] else None, timeout=60)
        require(after_second[2] == before_second[2] + 1, "second restore duplicated the managed run")
        require(run_identity(sandbox, checkout=original) == first_identity, "second startup restored or interrupted the first run")
        sandbox.run(["herdr", "workspace", "close", second_record["workspace_id"]], timeout=30)
        sandbox.wait_until("second close hook removed only its record", lambda: record_for(sandbox, config_dir) is None)
        require(run_identity(sandbox, checkout=original) == first_identity, "second close hook canceled the first run")
        rows = json.loads((config_dir / "launches.json").read_text())
        require(rows == [first_record], f"close hook lost another session's provenance: {rows!r}")
        print("session-isolation: homonymous checkouts, colliding local IDs, startup and workspace.closed stayed on their owning server")
    finally:
        for client in clients:
            client.close()
        for name in sessions:
            sandbox.run(["herdr", "--session", name, "server", "stop"], check=False, timeout=15)


@scenario("terminal-worktree")
def scenario_terminal_worktree(sandbox: Sandbox) -> None:
    """Reconnect from a linked worktree to its existing parent Herdr session and live run."""
    from e2e.support import LaunchFixture, picker_env
    config_dir = prepare_terminal(sandbox)
    clients = []
    try:
        first = open_terminal(sandbox, "worktree-source")
        clients.append(first)
        source = sandbox.wait_until("source launch", lambda: record_for(sandbox, config_dir), timeout=60)
        wait_wrapper_argv(sandbox, "codex")
        tab = next(pane["tab_id"] for pane in sandbox.list_panes(source["workspace_id"])
                   if pane["pane_id"] == source["editor_pane_id"])
        fixture = LaunchFixture(config_dir, source["workspace_id"], tab, source["editor_pane_id"])
        sandbox.run([sys.executable, str(ROOT / "scripts/herdr-ai-memory-picker")], cwd=sandbox.repo,
                    env=picker_env(sandbox, fixture, E2E_FZF_PICK="__new__", E2E_FZF_KEYS="w,enter",
                                   E2E_FZF_KEY_FILE=str(sandbox.root / "worktree-keys")),
                    input="feature\n\n", timeout=180)
        records = json.loads((config_dir / "launches.json").read_text())
        target = next(row for row in records if row["workstream_name"] == "feature")
        checkout = Path(target["checkout_root"])
        before = sandbox.wait_until("worktree managed run", lambda: run_identity(sandbox, "feature", checkout), timeout=60)
        first.detach()
        second = open_terminal(sandbox, "worktree-reconnected", cwd=checkout, agent="claude")
        clients.append(second)
        sandbox.wait_until("existing worktree UI", lambda: second.contains("feature"), timeout=60)
        require(run_identity(sandbox, "feature", checkout) == before, "worktree reconnection replaced its live run")
        sessions = sandbox.run_json(["herdr", "session", "list", "--json"])["sessions"]
        require(len([row for row in sessions if row["running"]]) == 1, f"worktree spawned another server: {sessions!r}")
        require(target["herdr_session"] == str(sandbox.socket_path()), "worktree changed owning session")
        second.detach()
        print("terminal-worktree: external call reused the parent session and preserved the worktree's run/PID/count")
    finally:
        for client in clients:
            client.close()
