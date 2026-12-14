"""fzf-backed modal selector with explicit normal and search controls."""

import re
import subprocess
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import cast

from .agents import canonical_harness, harness_label
from .codex_profiles import (
    ProfileConflict,
    discover_profiles,
    interactive_profiles,
    prepare_profiles,
)
from .confirmation import confirm, read_confirmation_key
from .errors import PluginError
from .models import CodexProfiles, Selection, Workstream
from .terminal_input import read_text
from .worktrees import GitWorktree

NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ROW_FIELDS = ("--delimiter=\t", "--with-nth=2..")
FzfExecutor = Callable[..., subprocess.CompletedProcess[str]]
BranchValidator = Callable[[str], str | None]
ConfirmationReader = Callable[[str], str]


def _accept_branch(_branch: str) -> str | None:
    """Accept branches when no repository validator was injected."""

    return None


class WorkstreamSelector:
    """Select resumable workstreams or request a new valid name.

    Usage example: ``WorkstreamSelector().choose(rows, duplicate_check)``.
    """

    def __init__(self, executor: FzfExecutor = subprocess.run, input_reader=read_text,
                 agents: tuple[str, ...] = ("codex",), initial_agent: str = "codex",
                 branch_validator: BranchValidator = _accept_branch,
                 confirm_reader: ConfirmationReader = read_confirmation_key,
                 switch_mode: bool = False, profiles_home: Path | None = None):
        """Inject fzf process, interactive readers and branch validator.

        Switch mode resumes destinations by default and disables worktree and
        destination lifecycle actions so the caller can reuse its own pane.
        Usage example: ``WorkstreamSelector(input_reader=read_text)``.
        """
        if not agents or initial_agent not in agents:
            raise PluginError(f"picker agents {(agents, initial_agent)!r}: expected initial agent in non-empty list")
        self.executor = executor
        self.input_reader = input_reader
        self.agents = agents
        self.selected_agent = initial_agent
        self.branch_validator = branch_validator
        self.confirm_reader = confirm_reader
        self.switch_mode = switch_mode
        self.profiles_home = profiles_home

    def prepare_codex_launch(self, selection: Selection, agent: str, checkout: Path,
                             saved: CodexProfiles | None) -> Selection:
        """Reuse saved profiles, offering recovery for conflicting skills or plugins."""
        if selection.codex_profiles is not None or agent != "codex":
            return selection
        if saved is not None:
            saved = interactive_profiles(saved, checkout, self.confirm_reader)
        elif self.profiles_home is not None:
            saved = choose_codex_profiles(self.profiles_home, checkout, executor=self.executor,
                                          confirm_reader=self.confirm_reader)
        else:
            return selection
        if saved is None:
            return Selection("cancel")
        return cast(Selection, replace(selection, codex_profiles=saved))

    def choose(self, workstreams: list[Workstream], duplicate_check: Callable[[str], bool],
               *, existing_worktrees: tuple[GitWorktree, ...] = ()) -> Selection:
        """Run picker until actionable; example: ``selector.choose([], lambda _: False)``."""
        fresh, worktree, selected_id = not self.switch_mode, False, None
        while True:
            key, row_id = self._run_fzf(
                workstreams, fresh, worktree, selected_id, self.selected_agent, existing_worktrees,
            )
            if key in {"h", "q"} or row_id is None:
                return Selection("cancel")
            match key:
                case "w" | "x" if self.switch_mode:
                    continue
                case "f":
                    fresh, selected_id = not fresh, row_id
                    continue
                case "a":
                    self.selected_agent, selected_id = self._choose_agent(), row_id
                    continue
                case "w":
                    worktree, selected_id = not worktree, row_id
                    continue
            if row_id.startswith("__worktree_"):
                match key:
                    case "enter" | "l":
                        return _select_existing_worktree(row_id, existing_worktrees)
                    case _ if key != "n":
                        continue
            selection = self._selection_for_row(
                key, row_id, workstreams, fresh, worktree, duplicate_check, self.selected_agent,
            )
            if selection is not None:
                return selection
            selected_id = row_id

    def _selection_for_row(self, key: str, row_id: str, workstreams: list[Workstream], fresh: bool,
                           worktree: bool, duplicate_check: Callable[[str], bool],
                           agent: str) -> Selection | None:
        if key == "n" or row_id == "__new__":
            return self._new_selection(duplicate_check, agent, worktree)
        if row_id == "__empty__":
            return None
        if worktree:
            return None
        selected = _selected_workstream(row_id, workstreams)
        if self.switch_mode and selected.active:
            return None
        if key == "x":
            return self._termination_selection(selected)
        if selected.active:
            return self._fresh_restart_selection(key, selected, fresh, agent)
        return Selection("resume", selected.name, fresh, agent,
                         checkout_root=selected.checkout_root)

    def _new_selection(self, duplicate_check: Callable[[str], bool], agent: str,
                       worktree: bool) -> Selection:
        effective_duplicate_check = (lambda _name: False) if worktree else duplicate_check
        try:
            name = self._read_new_name(effective_duplicate_check)
            branch = self._read_worktree_branch(name) if worktree else None
        except (EOFError, KeyboardInterrupt):
            return Selection("cancel")
        return Selection("new", name, agent=agent, worktree_branch=branch)

    def _fresh_restart_selection(self, key: str, selected: Workstream,
                                 fresh: bool, target_agent: str) -> Selection | None:
        if not fresh or key not in {"enter", "l"}:
            return None
        source = _agent_display_name(selected.latest_agent)
        target = harness_label(target_agent)
        prompt = (f"Terminate and sync '{selected.name}' ({source}) before starting "
                  f"{target} Fresh? [y/N]: ")
        if not confirm(prompt, self.confirm_reader):
            return None
        return Selection("restart_fresh", selected.name, True, target_agent,
                         checkout_root=selected.checkout_root)

    def _termination_selection(self, selected: Workstream) -> Selection | None:
        if not selected.active:
            return None
        agent = _agent_display_name(selected.latest_agent)
        prompt = f"Terminate run '{selected.name}' ({agent})? [y/N]: "
        if not confirm(prompt, self.confirm_reader):
            return None
        return Selection("terminate", selected.name, checkout_root=selected.checkout_root)

    def _run_fzf(self, workstreams: list[Workstream], fresh: bool, worktree: bool,
                 selected_id: str | None, agent: str,
                 existing_worktrees: tuple[GitWorktree, ...]) -> tuple[str, str | None]:
        lines = render_rows(workstreams, switch_mode=self.switch_mode)
        if not worktree:
            lines.extend(_worktree_row(index, item) for index, item in enumerate(existing_worktrees))
        arguments = fzf_arguments(fresh, _row_position(lines, selected_id), agent, worktree,
                                  self.switch_mode)
        output = self._invoke_fzf(arguments, lines)
        if not output:
            return "q", None
        key = output[0] or "enter"
        row_id = output[1].split("\t", 1)[0] if len(output) > 1 else None
        return key, row_id

    def _choose_agent(self) -> str:
        lines = [f"{agent}\t{harness_label(agent)}" for agent in self.agents]
        position = self.agents.index(self.selected_agent) + 1
        output = self._invoke_fzf(agent_fzf_arguments(position), lines)
        if not output:
            return self.selected_agent
        selected = output[0].split("\t", 1)[0]
        if selected not in self.agents:
            raise PluginError(f"selected agent {selected!r}: expected one of {self.agents!r}")
        return selected

    def _invoke_fzf(self, arguments: list[str], lines: list[str]) -> list[str]:
        result = self.executor(
            arguments, input="\n".join(lines) + "\n", check=False,
            capture_output=True, text=True,
        )
        if result.returncode not in {0, 1, 130}:
            raise PluginError(f"fzf exit {result.returncode}: expected selection or cancel")
        return result.stdout.rstrip("\n").splitlines()

    def _read_new_name(self, duplicate_check: Callable[[str], bool]) -> str:
        while True:
            candidate = self.input_reader("New workstream: ").strip()
            error = validate_new_name(candidate, duplicate_check)
            if error is None:
                return candidate
            print(error)

    def _read_worktree_branch(self, suggested: str) -> str:
        while True:
            branch = self.input_reader(f"Worktree branch [{suggested}]: ").strip() or suggested
            error = self.branch_validator(branch)
            if error is None:
                return branch
            print(error)


class _ProfileChoiceCancelled(Exception):
    pass


def _select_existing_worktree(row_id: str, worktrees: tuple[GitWorktree, ...]) -> Selection:
    for index, worktree in enumerate(worktrees):
        if row_id == f"__worktree_{index}":
            return Selection("open_worktree", checkout_root=worktree.checkout.root)
    raise PluginError(f"selected row {row_id!r}: expected a listed Git worktree")


def choose_codex_profiles(home: Path, checkout: Path, current: CodexProfiles | None = None,
                          executor: FzfExecutor = subprocess.run, *,
                          confirm_reader: ConfirmationReader = read_confirmation_key) -> CodexProfiles | None:
    """Select installed profiles, returning an empty selection for Default."""
    catalog = tuple(discover_profiles(home))
    if not catalog:
        return CodexProfiles()
    marked = set(current.names if current else ()) & set(catalog)
    position = 1
    try:
        while True:
            lines = [f"{name}\t{'[x]' if name in marked else '[ ]'} {name}" for name in catalog]
            key, name = _profile_fzf(lines, executor, position)
            if key == "enter":
                break
            position = catalog.index(name) + 1
            if name in marked:
                marked.remove(name)
            else:
                marked.add(name)
        if not marked:
            return CodexProfiles(home=str(home))
        profiles = prepare_profiles(home, tuple(marked), cwd=checkout)
        if (current is not None and set(current.names) == marked
                and current.digest == profiles.digest and current.home == profiles.home):
            return current
        return profiles
    except ProfileConflict as error:
        if error.selection is None:
            raise
        return interactive_profiles(error.selection, checkout, confirm_reader)
    except _ProfileChoiceCancelled:
        return None


def _profile_fzf(lines: list[str], executor: FzfExecutor, position: int) -> tuple[str, str]:
    arguments = [
        "fzf", "--disabled", "--no-multi", "--layout=reverse", *_ROW_FIELDS,
        "--prompt=Codex profiles> ",
        "--header=j/k navigate · Space marks · Enter confirms · none marked uses Default · Esc cancels",
        "--expect=space,enter", "--bind=j:down,k:up,g:first,G:last,h:abort,q:abort,esc:abort",
        f"--bind=load:pos({position})",
    ]
    result = executor(arguments, input="\n".join(lines) + "\n", check=False,
                      capture_output=True, text=True)
    if result.returncode in {1, 130}:
        raise _ProfileChoiceCancelled
    output = result.stdout.splitlines()
    if result.returncode != 0 or len(output) != 2 or output[0] not in {"space", "enter"} or output[1] not in lines:
        raise PluginError("Codex profiles: expected a selection from fzf")
    return output[0], output[1].split("\t", 1)[0]


def validate_new_name(name: str, duplicate_check: Callable[[str], bool]) -> str | None:
    """Return actionable error for invalid or duplicate workstream name.

    Usage example: ``validate_new_name("feature", lambda _: False) is None``.
    """
    if not NAME_PATTERN.fullmatch(name):
        return f"invalid name {name!r}: expected ^[a-z0-9][a-z0-9._-]{{0,63}}$"
    if duplicate_check(name):
        return f"duplicate name {name!r}: expected a new name in this checkout"
    return None


def render_rows(workstreams: list[Workstream], *, switch_mode: bool = False) -> list[str]:
    """Render stable ids plus user-facing rows, dimming active runs.

    Usage example: ``render_rows([])[0].startswith('__new__')``.
    """
    rows = ["__new__\t+ New workstream"]
    if not workstreams:
        empty = "No other workstreams in this checkout" if switch_mode else "No workstream in this checkout"
        rows.append(f"__empty__\t\x1b[2m{empty}\x1b[0m")
        return rows
    duplicate_names = [item.name for item in workstreams]
    for index, item in enumerate(workstreams):
        agent = _agent_display_name(item.latest_agent)
        activity = datetime.fromtimestamp(item.last_activity / 1_000_000).strftime("%Y-%m-%d %H:%M")
        checkout = f" [{item.checkout_root.name}]" if item.checkout_root else ""
        label = f"{item.name:<24} {agent:<14} {activity}{checkout}"
        row_id = item.name if duplicate_names.count(item.name) == 1 else f"{item.name}@@{index}"
        rows.append(f"{row_id}\t\x1b[2m{label}  [in use]\x1b[0m" if item.active else f"{row_id}\t{label}")
    return rows


def _worktree_row(index: int, worktree: GitWorktree) -> str:
    root = str(worktree.checkout.root)
    repository = str(worktree.repository_root)
    ref = worktree.branch or f"detached {worktree.commit[:12]}"
    label = f"Open existing worktree · {ref} · {root} · repository {repository}"
    visible = "".join(character if character.isprintable() else ascii(character)[1:-1]
                      for character in label)
    return f"__worktree_{index}\t{visible}"


def _selected_workstream(row_id: str, workstreams: list[Workstream]) -> Workstream:
    duplicate_names = [item.name for item in workstreams]
    for index, item in enumerate(workstreams):
        expected = item.name if duplicate_names.count(item.name) == 1 else f"{item.name}@@{index}"
        if row_id == expected:
            return item
    raise PluginError(f"selected row {row_id!r}: expected rendered workstream id")


def _row_position(lines: list[str], selected_id: str | None) -> int | None:
    if selected_id is None:
        return None
    return next((index for index, line in enumerate(lines, 1)
                 if line.startswith(f"{selected_id}\t")), None)


def fzf_arguments(fresh: bool = True, row_position: int | None = None,
                  agent: str = "codex", worktree: bool = False,
                  switch_mode: bool = False) -> list[str]:
    """Return picker keyboard contract; example: ``fzf_arguments()[0] == "fzf"``."""
    fresh_state = "ON — new session" if fresh else "OFF — continue session"
    navigation = "j/k navigate · l/Enter opens/restarts Fresh · x terminates [in use]"
    agent_state = harness_label(agent)
    worktree_state = "ON — new only" if worktree else "OFF"
    keys = "j,k,l,f,w,x,a,h,q,n,/"
    expected = "enter,l,f,w,x,a,n,h,q"
    destination = f"Worktree: {worktree_state} · w toggles · "
    if switch_mode:
        navigation = "j/k navigate · l/Enter switches · [in use] unavailable"
        destination = "Same pane · "
        keys = "j,k,l,f,a,h,q,n,/"
        expected = "enter,l,f,a,n,h,q"
    normal_footer = (f"Agent: {agent_state} · a chooses · Fresh: {fresh_state} · f toggles · "
                     f"{destination}{navigation} · h/q cancels · n new · / search")
    search_footer = "Search: type to filter · Esc returns to normal mode"
    enter_search = f"/:enable-search+change-header({search_footer})+unbind({keys})+rebind(esc)"
    leave_search = (f"esc:disable-search+clear-query+change-header({normal_footer})"
                    f"+rebind({keys})+unbind(esc)")
    start_action = "start:unbind(esc)" if row_position is None else f"start:pos({row_position})+unbind(esc)"
    return [
        "fzf", "--ansi", "--disabled", *_ROW_FIELDS,
        "--prompt=Workstreams> ", f"--header={normal_footer}", f"--expect={expected}",
        "--bind=j:down,k:up", f"--bind={enter_search}",
        f"--bind={leave_search}", f"--bind={start_action}",
    ]


def agent_fzf_arguments(row_position: int) -> list[str]:
    """Return fzf argv for explicit agent choice; example: ``agent_fzf_arguments(1)``."""
    return [
        "fzf", "--ansi", "--disabled", *_ROW_FIELDS,
        "--prompt=Agent> ", "--header=Choose agent · j/k navigate · Enter confirms · q cancels",
        "--bind=j:down,k:up,q:abort", f"--bind=start:pos({row_position})",
    ]


def _agent_display_name(agent: str | None) -> str:
    if agent is None:
        return "no agent"
    try:
        return harness_label(canonical_harness(agent))
    except PluginError:
        return agent
