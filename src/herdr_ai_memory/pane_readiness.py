"""Validate pane ownership and wait for the same shell to become idle."""

import time
from pathlib import Path

from .commands import HerdrClient
from .errors import PluginError
from .worktrees import require_checkout

SHELL_READY_ATTEMPTS = 50
SHELL_READY_POLL_SECONDS = 0.1


def _require_pane(panes: list[dict], pane_id: str, checkout: Path) -> dict:
    matches = [pane for pane in panes if pane.get("pane_id") == pane_id]
    if len(matches) != 1:
        raise PluginError(f"pane {pane_id!r}: expected exactly one pane in restored workspace")
    pane = matches[0]
    raw_cwd = pane.get("cwd")
    if not isinstance(raw_cwd, str) or not raw_cwd:
        raise PluginError(f"pane {pane_id!r} cwd {raw_cwd!r}: expected checkout path")
    try:
        pane_cwd = Path(raw_cwd).resolve(strict=True)
    except OSError as error:
        raise PluginError(f"pane {pane_id!r} cwd {raw_cwd!r}: expected existing path") from error
    if pane_cwd != checkout:
        raise PluginError(f"pane {pane_id!r} cwd {pane_cwd}: expected checkout {checkout}")
    return pane


def _is_idle_shell(process_info: dict) -> bool:
    shell_pid = process_info.get("shell_pid")
    foreground_group = process_info.get("foreground_process_group_id")
    foreground = process_info.get("foreground_processes")
    if not isinstance(shell_pid, int) or foreground_group not in {None, shell_pid}:
        return False
    if not isinstance(foreground, list):
        return False
    # Herdr 0.8 reports the interactive shell itself as the foreground process
    # of an idle pane; only that exact shell (or an empty list) means idle.
    return all(isinstance(entry, dict) and entry.get("pid") == shell_pid for entry in foreground)


def require_idle_pane(client: HerdrClient, workspace_id: str, pane_id: str, checkout: Path,
                       *, idle_attempts: int = 1, sleeper=None, shell_pid: int | None = None,
                       repository_id: str | None = None) -> int:
    """Return the idle shell PID, validating pane and shell identity on every poll."""
    if not isinstance(idle_attempts, int) or idle_attempts < 1:
        raise PluginError(f"idle_attempts {idle_attempts!r}: expected positive integer")
    sleep = time.sleep if sleeper is None else sleeper
    for attempt in range(idle_attempts):
        _require_pane(client.list_panes(workspace_id), pane_id, checkout)
        info = client.process_info(pane_id)
        current_shell = info.get("shell_pid")
        if not isinstance(current_shell, int) or (shell_pid is not None and current_shell != shell_pid):
            raise PluginError(f"pane {pane_id!r} shell {current_shell!r}: expected unchanged shell {shell_pid!r}")
        shell_pid = current_shell
        if _is_idle_shell(info):
            if repository_id is not None:
                require_checkout(checkout, repository_id, observed=Path(f"/proc/{shell_pid}/cwd"))
            return shell_pid
        if attempt + 1 < idle_attempts:
            sleep(SHELL_READY_POLL_SECONDS)
    raise PluginError(f"pane {pane_id!r}: expected idle shell before launch after {idle_attempts} check(s)",
                      code="pane_busy")

