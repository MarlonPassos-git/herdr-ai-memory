"""Open or reconnect a checkout's Herdr UI in the calling terminal."""

import json
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from .ai_memory_api import AiMemoryRunClient
from .commands import HerdrClient
from .config import PLUGIN_ID, ensure_config, load_config, plugin_config_dir
from .database import WorkstreamRepository
from .errors import PluginError
from .lifecycle import RunTerminator
from .locking import file_lock
from .pane_readiness import _is_idle_shell, _require_pane
from .preflight import require_database, require_executables
from .processes import ProcfsInspector, parse_local_lease_pid
from .projects import record_scope, resolve_project_scope
from .registry import LaunchRegistry
from .scope import resolve_checkout_root
from .sessions import (
    HerdrSession,
    automatic_session_name,
    checkout_lock_path,
    list_sessions,
    session_from_row,
)
from .startup import StartupRestorer

STARTUP_TIMEOUT = 30
_CONFIG_NAME = "config.toml"
_REGISTRY_NAME = "launches.json"


@dataclass(frozen=True)
class WorkspaceTarget:
    workspace_id: str
    tab_id: str
    pane_id: str


def launch_terminal(herdr: str, cwd: Path, agent: str | None,
                    environment: dict[str, str], runner=subprocess.run,
                    spawner=subprocess.Popen, *, session_name: str | None = None,
                    new_session: str | None = None) -> int:
    """Bootstrap via official CLI, then attach with inherited terminal descriptors.

    Selection and mutations finish before attach. The background server is never
    stopped when this client exits, including attach errors and terminal HUP.
    """
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise PluginError("terminal bootstrap: expected an interactive terminal on stdin and stdout")
    checkout = resolve_checkout_root(cwd)
    config_dir = plugin_config_dir(herdr, runner)
    with file_lock(config_dir / "locks" / "config.lock"):
        ensure_config(config_dir / _CONFIG_NAME)
        config = load_config(config_dir / _CONFIG_NAME)
    # Never allow an inherited socket to redirect the new headless server.
    env = {key: value for key, value in environment.items()
           if key not in {"HERDR_SOCKET_PATH", "HERDR_SESSION"}}
    # Session selection/creation spans checkouts now. Serialize discovery so
    # simultaneous first calls cannot each start a different server.
    with file_lock(config_dir / "locks" / "bootstrap.lock"):
        rows = list_sessions(herdr, env, runner)
        _migrate_legacy(herdr, checkout, config_dir, config.database_path, env, rows)
        session = _select_session(checkout, config_dir, rows, runner, session_name, new_session)
        if session is None:
            from .app import _picker_harnesses
            _, initial_agent = _picker_harnesses(
                {**env, **({"HERDR_AI_MEMORY_AGENT": agent} if agent else {})}, config,
            )
            require_executables(initial_agent, herdr)
            require_database(config)
            # Let Herdr own directory/socket naming. Discover its new
            # session after starting it rather than guessing socket paths.
            session = _start_session(herdr, new_session or "default", checkout, config_dir, env, runner, spawner)
        elif not any(row["running"] and session_from_row(row) == session for row in rows):
            session = _start_session(herdr, session.name, checkout, config_dir, env, runner, spawner)
        client = HerdrClient(herdr, runner, session, env)
        _wait_ready(client)
        print(f"Herdr session: {session.name}", file=sys.stderr)
        registry = LaunchRegistry(config_dir / _REGISTRY_NAME, session)
        with file_lock(checkout_lock_path(config_dir, checkout)):
            _prepare_workspace(client, checkout, registry, agent, env, runner, cwd)
    result = runner([herdr, "--session", session.name], cwd=checkout,
                    env=session.environment(env), check=False)
    if result.returncode:
        raise PluginError(f"Herdr attach to {session.name!r} failed (exit {result.returncode}); retry to reconnect")
    return 0


def _start_session(herdr, name, checkout, config_dir, environment, runner, spawner) -> HerdrSession:
    log_path = config_dir / f"bootstrap-{name}.log"
    with log_path.open("ab") as log:
        try:
            process = spawner([herdr, "--session", name, "server"], cwd=checkout,
                              env={**environment, "HERDR_SESSION": name},
                              stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                              start_new_session=True)
        except OSError as error:
            raise PluginError(f"Herdr server start for {name!r} failed: {error}") from error
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        rows = list_sessions(herdr, environment, runner)
        ready = [row for row in rows if row["name"] == name and row["running"]]
        if ready:
            session = session_from_row(ready[0])
            client = HerdrClient(herdr, runner, session, environment)
            _wait_ready(client)
            _wait_startup(client)
            return session
        if process.poll() is not None:
            raise PluginError(f"Herdr server start for {name!r} exited {process.returncode}; see {log_path}")
        time.sleep(0.1)
    raise PluginError(f"Herdr server readiness for {name!r} timed out after {STARTUP_TIMEOUT}s; see {log_path}")


def _wait_ready(client: HerdrClient) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    detail = "server unavailable"
    while time.monotonic() < deadline:
        try:
            client.invoke_json(["workspace", "list"])
            return
        except PluginError as error:
            detail = str(error)
            time.sleep(0.1)
    raise PluginError(f"Herdr workspace readiness timed out after {STARTUP_TIMEOUT}s: {detail}")


def _wait_startup(client: HerdrClient) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        logs = client.invoke_json(["plugin", "log", "list", "--plugin", PLUGIN_ID, "--limit", "100"])
        rows = logs.get("result", {}).get("logs", [])
        startup = [row for row in rows if row.get("event") == "startup"]
        if startup and all(row.get("status") == "succeeded" for row in startup):
            return
        failed = [row for row in startup if row.get("status") == "failed"]
        if failed:
            raise PluginError("Herdr startup restore failed; the server is still running. "
                              "Retry herdr-ai-memory to reconnect:\n" + failed[0].get("stderr", "").strip())
        time.sleep(0.1)
    raise PluginError("Herdr startup restore timed out; expected the enabled plugin's startup hook")


def _select_session(checkout, config_dir, rows, runner, session_name, new_session) -> HerdrSession | None:
    if new_session is not None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", new_session) or new_session in {".", ".."}:
            raise PluginError(f"new session name {new_session!r}: expected 1-64 ASCII letters, digits, '.', '_' or '-'")
        if any(row["name"] == new_session for row in rows):
            raise PluginError(f"new session name {new_session!r}: already exists; use --session {new_session}")
        return None
    if session_name is not None:
        matches = [row for row in rows if row["name"] == session_name]
        if len(matches) != 1:
            raise PluginError(f"session name {session_name!r}: expected an existing session; use --new-session NAME to create one")
        return session_from_row(matches[0])
    records = LaunchRegistry(config_dir / _REGISTRY_NAME).all()
    identities = {record.herdr_session for record in records if record.checkout_root == str(checkout)}
    if None in identities:
        raise PluginError("legacy launch: cannot locate its Herdr session without a certified live run")
    known = {session_from_row(row).socket_path for row in rows}
    if not identities.issubset(known):
        raise PluginError("recorded session: expected an existing Herdr session; preserving launch provenance")
    candidates = [row for row in rows if row["running"] or session_from_row(row).socket_path in identities]
    candidates = sorted(candidates or rows, key=lambda row: (not row["running"], row["name"]))
    if not candidates:
        return None
    selected = _choose(candidates, lambda row: _session_label(row, records, checkout),
                       "Herdr session> ", runner, key=lambda row: session_from_row(row).socket_path,
                       header="Choose a session to connect or restart. Enter: connect | Esc: cancel\n"
                              "Create a separate session with herdr-ai-memory --new-session NAME")
    return session_from_row(selected)


def _session_label(row, records, checkout):
    owned = [record for record in records if record.herdr_session == session_from_row(row).socket_path]
    local = sorted({record.workstream_name for record in owned if record.checkout_root == str(checkout)})
    projects = sorted({Path(record.checkout_root).name for record in owned})
    summary = ", ".join(local) if local else ", ".join(projects) or "no managed work"
    state = "running" if row["running"] else "stopped"
    automatic = re.fullmatch(r"ai-memory-(.+)-([a-f0-9]{16})", row["name"])
    name = f"{automatic[1]} [{automatic[2][:8]}]" if automatic else row["name"]
    return f"{name}  |  {state}  |  {summary}"


def _choose(items, label, prompt, runner, *, key, header):
    if len(items) == 1:
        return items[0]
    # fzf returns the original ID field; display labels never become targets.
    lines = {key(item) + "\t" + " ".join(label(item).split()): item for item in items}
    result = runner(["fzf", "--prompt=" + prompt, "--no-multi", "--delimiter=\t",
                     "--with-nth=2..", "--header=" + header],
                    input="\n".join(lines) + "\n",
                    text=True, capture_output=True, check=False)
    if result.returncode in {1, 130}:
        raise PluginError("Herdr connection selection canceled; existing work is preserved")
    selected = lines.get(result.stdout.rstrip("\n"))
    if result.returncode or selected is None:
        raise PluginError("Herdr connection selection: expected exactly one listed target")
    return selected


def _prepare_workspace(client, checkout, registry, agent, environment, runner, source_cwd=None):
    records = [record for record in registry.all() if record.checkout_root == str(checkout)]
    if records:
        _reconnect_managed_workspace(client, checkout, registry, environment, runner, records)
        return
    target = _prepare_initial_target(client, checkout, registry, agent, runner)
    _open_initial_picker(client, checkout, registry, agent, environment, runner, source_cwd, target)


def _reconnect_managed_workspace(client, checkout, registry, environment, runner, records):
    targets = {}
    for record in records:
        if record.herdr_session != registry.session_id:
            raise PluginError("legacy launch: expected a certified Herdr session before reconnecting")
        panes = client.list_panes(record.workspace_id)
        _require_pane(panes, record.pane_id, checkout)
        if record.editor_pane_id:
            _require_pane(panes, record.editor_pane_id, checkout)
        targets.setdefault(record.workspace_id, []).append(record)
    workspace_id = _choose(list(targets),
                           lambda target: ", ".join(f"{record.workstream_name} ({record.agent})"
                                                    for record in targets[target]) + f"  [{target}]",
                           "Herdr workspace> ", runner, key=str,
                           header=f"Session: {client.session.name} | Checkout: {checkout}\n"
                                  "Enter: open workspace | Esc: cancel")
    client.focus_workspace(workspace_id)
    for record in targets[workspace_id]:
        _restore_selected_launch(client, checkout, registry, environment, record)


def _restore_selected_launch(client, checkout, registry, environment, record):
    # Resolve a name collision while the chosen workspace's managed shell is idle.
    if not record.ai_memory_workspace or not record.ai_memory_project:
        return
    if not _is_idle_shell(client.process_info(record.pane_id)):
        return
    config = load_config(registry.path.parent / _CONFIG_NAME)
    repository = WorkstreamRepository(config.database_path)
    api = AiMemoryRunClient(environment, database_path=config.database_path)
    scope = resolve_project_scope(record_scope(record, checkout), repository, registry.path.parent, api=api)
    if scope.project_id is not None:
        record = replace(record, ai_memory_project_id=scope.project_id)
        StartupRestorer(client, repository, api, ProcfsInspector(), registry).restore_record(record)


def _prepare_initial_target(client, checkout, registry, agent, runner):
    panes = client.list_all_panes()
    candidates = [pane for pane in panes if isinstance(pane.get("cwd"), str)
                  and Path(pane["cwd"]).resolve() == checkout]
    workspace_ids = {pane.get("workspace_id") for pane in candidates}
    if candidates:
        workspace_id = _choose(sorted(workspace_ids), lambda target: f"{checkout.name} shell  [{target}]",
                               "Herdr workspace> ", runner, key=str,
                               header=f"Session: {client.session.name} | Enter: open workspace | Esc: cancel")
        owned = [pane for pane in panes if pane.get("workspace_id") == workspace_id]
        if len(owned) != 1 or len([pane for pane in candidates if pane.get("workspace_id") == workspace_id]) != 1:
            raise PluginError(f"workspace {workspace_id!r}: expected a managed launch or one checkout shell pane")
        pane = owned[0]
        return WorkspaceTarget(workspace_id, pane.get("tab_id", ""), pane["pane_id"])
    # Preflight precedes workspace/layout mutations on the first launch.
    config = load_config(registry.path.parent / _CONFIG_NAME)
    require_executables(agent or config.default_agent, client.executable)
    require_database(config)
    response = client.invoke_json(["workspace", "create", "--cwd", str(checkout),
                                   "--label", checkout.name, "--no-focus"])
    try:
        result = response["result"]
        return WorkspaceTarget(result["workspace"]["workspace_id"],
                                 result["tab"]["tab_id"], result["root_pane"]["pane_id"])
    except (KeyError, TypeError) as error:
        raise PluginError("Herdr workspace creation: expected workspace, tab, and root pane IDs") from error


def _open_initial_picker(client, checkout, registry, agent, environment, runner, source_cwd, target):
    if not all((target.workspace_id, target.tab_id, target.pane_id)):
        raise PluginError(f"Herdr workspace topology {target!r}: expected workspace, tab, and pane IDs")
    client.focus_workspace(target.workspace_id)
    info = client.process_info(target.pane_id)
    marker = _marker_path(registry.path.parent, checkout)
    pending = _read_pending(marker)
    if pending and pending.get("session") == registry.session_id and pending.get("shell_pid") == info.get("shell_pid"):
        return
    if not _is_idle_shell(info):
        raise PluginError(f"pane {target.pane_id!r}: expected idle shell for the initial picker")
    config = load_config(registry.path.parent / _CONFIG_NAME)
    require_executables(agent or config.default_agent, client.executable)
    require_database(config)
    token = uuid.uuid4().hex
    marker.write_text(json.dumps({"session": registry.session_id, "shell_pid": info["shell_pid"],
                                  "token": token}), encoding="utf-8")
    from .app import _open_popup
    popup_env = {**environment, "HERDR_AI_MEMORY_BOOTSTRAP_TOKEN": token}
    try:
        status = _open_popup(client.executable, target.pane_id, target.tab_id, target.workspace_id,
                             source_cwd or checkout, agent, client.session, popup_env, runner)
        if status:
            raise PluginError(f"Herdr initial picker failed (exit {status}); retry to reconnect")
    except (OSError, PluginError):
        marker.unlink(missing_ok=True)
        raise


def _marker_path(config_dir: Path, checkout: Path) -> Path:
    return config_dir / f"bootstrap-{automatic_session_name(checkout)}.json"


def _read_pending(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("token"), str):
            raise ValueError("expected bootstrap marker with picker token")
        return value
    except (OSError, ValueError) as error:
        raise PluginError(f"bootstrap marker {path}: expected valid pending picker: {error}") from error


def finish_initial_picker(environment: dict[str, str]) -> None:
    """Clear only this bootstrap's pending popup, including cancel/error exits."""
    token = environment.get("HERDR_AI_MEMORY_BOOTSTRAP_TOKEN")
    if not token:
        return
    checkout = resolve_checkout_root(Path(environment["HERDR_AI_MEMORY_SOURCE_CWD"]).resolve(strict=True))
    config_dir = Path(environment["HERDR_PLUGIN_CONFIG_DIR"])
    with file_lock(checkout_lock_path(config_dir, checkout)):
        marker = _marker_path(config_dir, checkout)
        pending = _read_pending(marker)
        if pending and pending["token"] == token:
            marker.unlink()


def _migrate_legacy(herdr, checkout, config_dir, database_path, environment, rows):
    records = [record for record in LaunchRegistry(config_dir / _REGISTRY_NAME).all()
               if record.checkout_root == str(checkout) and record.herdr_session is None]
    if not records:
        return
    repository = WorkstreamRepository(database_path)
    procfs = ProcfsInspector()
    for record in records:
        candidates = [run for run in repository.active_for_checkout(checkout)
                      if run.name == record.workstream_name and run.latest_agent == record.agent
                      and (not record.ai_memory_workspace or run.workspace_name == record.ai_memory_workspace)]
        if len(candidates) != 1 or candidates[0].active_run is None:
            raise PluginError("legacy launch: expected exactly one live managed run for session certification")
        workstream = candidates[0]
        wrapper = procfs.snapshot(parse_local_lease_pid(workstream.active_run.lease_owner))
        if wrapper is None:
            raise PluginError("legacy launch: process is absent; preserving unassigned provenance")
        socket_path = wrapper.environment.get("HERDR_SOCKET_PATH", "")
        matches = [row for row in rows if row["running"]
                   and str(Path(row["socket_path"]).resolve()) == str(Path(socket_path).resolve())]
        if len(matches) != 1:
            raise PluginError("legacy launch: expected the live process's unique local Herdr server")
        session = session_from_row(matches[0])
        registry = LaunchRegistry(config_dir / _REGISTRY_NAME, session)
        terminator = RunTerminator(HerdrClient(herdr, session=session, environment=environment),
                                  procfs, AiMemoryRunClient(database_path=database_path), registry)
        with file_lock(checkout_lock_path(config_dir, checkout)):
            terminator.certify_legacy(record, workstream, wrapper)
