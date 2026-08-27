"""fzf-backed modal selector with explicit normal and search controls."""

from collections.abc import Callable
from datetime import datetime
import re
import subprocess

from .errors import PluginError
from .models import Selection, Workstream

NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
FzfExecutor = Callable[..., subprocess.CompletedProcess[str]]


class WorkstreamSelector:
    """Select resumable workstreams or request a new valid name.

    Usage example: ``WorkstreamSelector().choose(rows, duplicate_check)``.
    """

    def __init__(self, executor: FzfExecutor = subprocess.run, input_reader=input):
        """Inject fzf process and interactive name reader.

        Usage example: ``WorkstreamSelector(subprocess.run, input)``.
        """
        self.executor = executor
        self.input_reader = input_reader

    def choose(self, workstreams: list[Workstream], duplicate_check: Callable[[str], bool]) -> Selection:
        """Run picker until selection is actionable or cancelled.

        Usage example: ``selector.choose([], lambda name: False)``.
        """
        while True:
            key, row_id = self._run_fzf(workstreams)
            if key in {"h", "q"} or row_id is None:
                return Selection("cancel")
            if key == "n" or row_id == "__new__":
                return Selection("new", self._read_new_name(duplicate_check))
            if row_id == "__empty__":
                continue
            selected = next(item for item in workstreams if item.name == row_id)
            if key == "x" and selected.active and self._confirm_termination(selected):
                return Selection("terminate", selected.name)
            if not selected.active:
                return Selection("resume", selected.name)

    def _confirm_termination(self, selected: Workstream) -> bool:
        agent = selected.latest_agent or "sem agente"
        prompt = f"Encerrar execução '{selected.name}' ({agent})? [y/N]: "
        return self.input_reader(prompt).strip().lower() in {"y", "yes", "s", "sim"}

    def _run_fzf(self, workstreams: list[Workstream]) -> tuple[str, str | None]:
        lines = render_rows(workstreams)
        result = self.executor(
            fzf_arguments(), input="\n".join(lines) + "\n", check=False,
            capture_output=True, text=True,
        )
        if result.returncode not in {0, 1, 130}:
            raise PluginError(f"fzf exit {result.returncode}: expected selection or cancel")
        output = result.stdout.rstrip("\n").splitlines()
        if not output:
            return "q", None
        key = output[0] or "enter"
        row_id = output[1].split("\t", 1)[0] if len(output) > 1 else None
        return key, row_id

    def _read_new_name(self, duplicate_check: Callable[[str], bool]) -> str:
        while True:
            candidate = self.input_reader("Novo workstream: ").strip()
            error = validate_new_name(candidate, duplicate_check)
            if error is None:
                return candidate
            print(error)


def validate_new_name(name: str, duplicate_check: Callable[[str], bool]) -> str | None:
    """Return actionable error for invalid or duplicate workstream name.

    Usage example: ``validate_new_name("feature", lambda _: False) is None``.
    """
    if not NAME_PATTERN.fullmatch(name):
        return f"nome {name!r} inválido: esperado ^[a-z0-9][a-z0-9._-]{{0,63}}$"
    if duplicate_check(name):
        return f"nome {name!r} duplicado: esperado nome novo neste checkout"
    return None


def render_rows(workstreams: list[Workstream]) -> list[str]:
    """Render stable ids plus user-facing rows, dimming active runs.

    Usage example: ``render_rows([])[0].startswith('__new__')``.
    """
    rows = ["__new__\t+ Novo workstream"]
    if not workstreams:
        rows.append("__empty__\t\x1b[2mNenhum workstream neste checkout\x1b[0m")
        return rows
    for item in workstreams:
        agent = item.latest_agent or "sem agente"
        activity = datetime.fromtimestamp(item.last_activity / 1_000_000).strftime("%Y-%m-%d %H:%M")
        label = f"{item.name:<24} {agent:<14} {activity}"
        rows.append(f"{item.name}\t\x1b[2m{label}  [em uso]\x1b[0m" if item.active else f"{item.name}\t{label}")
    return rows


def fzf_arguments() -> list[str]:
    """Return fzf argv implementing normal/search mode keyboard contract.

    Usage example: ``fzf_arguments()[0] == "fzf"``.
    """
    normal_footer = "Normal: j/k navegam · l/Enter abre · x encerra [em uso] · h/q cancela · n novo · / busca"
    search_footer = "Busca: digite para filtrar · Esc volta ao modo normal"
    enter_search = f"/:enable-search+change-header({search_footer})+unbind(j,k,l,x,h,q,n,/)+rebind(esc)"
    leave_search = f"esc:disable-search+clear-query+change-header({normal_footer})+rebind(j,k,l,x,h,q,n,/)+unbind(esc)"
    return [
        "fzf", "--ansi", "--disabled", "--delimiter=\t", "--with-nth=2..",
        "--prompt=Workstreams> ", f"--header={normal_footer}", "--expect=enter,l,x,n,h,q",
        "--bind=j:down,k:up", f"--bind={enter_search}",
        f"--bind={leave_search}", "--bind=start:unbind(esc)",
    ]
