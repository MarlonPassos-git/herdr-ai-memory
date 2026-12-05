"""Build and execute Herdr commands with rollback-aware layout changes."""

import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .agents import HARNESS_EXECUTABLES
from .errors import PluginError
from .models import CodexProfiles, WorktreeTarget, is_codex_session_id
from .sessions import HerdrSession

CommandExecutor = Callable[..., subprocess.CompletedProcess[str]]
WORKSTREAM_TOKEN = "ai_memory_workstream"
CODEX_PROFILES_TOKEN = "codex_profiles"
METADATA_SOURCE = "plugin:herdr-ai-memory"


def _ignore_agent_pane(pane_id: str) -> None:
    """Accept optional launch notification when no registry is attached."""
    if not pane_id:
        return


class HerdrClient:
    """Call Herdr CLI through an injected process boundary.

    Usage example: ``HerdrClient("herdr").focus("pane-1")``.
    """

    def __init__(self, executable: str, executor: CommandExecutor = subprocess.run,
                 session: HerdrSession | None = None, environment: dict[str, str] | None = None):
        """Inject Herdr executable and subprocess boundary.

        Usage example: ``HerdrClient("herdr", subprocess.run)``.
        """
        self.executable = executable
        self.executor = executor
        self.session = session
        self.environment = dict(os.environ) if environment is None else dict(environment)

    def invoke(self, arguments: list[str]) -> subprocess.CompletedProcess[str]:
        """Run one command that may have no successful output.

        Usage example: ``client.invoke(["pane", "run", "p1", "nvim ."])``.
        """
        options = {"env": self.session.environment(self.environment)} if self.session else {}
        try:
            result = self.executor(
                [self.executable, *arguments], check=False, capture_output=True, text=True,
                **options, timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise PluginError(f"Herdr command {shlex.join(arguments)!r} failed: {error}") from error
        if result.returncode != 0:
            joined = shlex.join(arguments)
            raise PluginError(f"herdr command {joined!r} failed: {result.stderr.strip()}")
        return result

    def invoke_json(self, arguments: list[str]) -> dict:
        """Run one command and decode its deterministic JSON response.

        Usage example: ``client.invoke_json(["pane", "current"])``.
        """
        result = self.invoke(arguments)
        try:
            response = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise PluginError(f"herdr output {result.stdout!r}: expected JSON object") from error
        if not isinstance(response, dict):
            raise PluginError(f"herdr output {response!r}: expected JSON object")
        return response

    def split(self, pane_id: str, direction: str, ratio: float, cwd: Path) -> str:
        """Split pane and return created pane ID.

        Usage example: ``client.split("pane-1", "down", 0.15, Path.cwd())``.
        """
        response = self.invoke_json([
            "pane", "split", pane_id, "--direction", direction, "--ratio", str(ratio),
            "--cwd", str(cwd), "--no-focus",
        ])
        try:
            return str(response["result"]["pane"]["pane_id"])
        except (KeyError, TypeError) as error:
            raise PluginError(f"herdr split output {response!r}: expected result.pane.pane_id") from error

    def run(self, pane_id: str, command: str) -> None:
        """Submit one safely constructed command to a pane.

        Usage example: ``client.run("pane-1", "nvim .")``.
        """
        self.invoke(["pane", "run", pane_id, command])

    def report_workstream(self, pane_id: str, name: str | None,
                          *, profiles: CodexProfiles | None = None) -> bool:
        """Set or clear this plugin's pane token; warn on cosmetic failures.

        Launches remain valid when an older or unavailable Herdr cannot accept
        metadata. This does not rename panes or change agent identity/state.
        Example: ``client.report_workstream("w1:p2", "feature")``.
        """
        arguments = ["pane", "report-metadata", pane_id, "--source", METADATA_SOURCE]
        if name is None:
            arguments.extend(["--clear-token", WORKSTREAM_TOKEN])
        else:
            arguments.extend(["--token", f"{WORKSTREAM_TOKEN}={name}"])
        if profiles is not None:
            if profiles.label:
                arguments.extend(["--token", f"{CODEX_PROFILES_TOKEN}={profiles.label}"])
            else:
                arguments.extend(["--clear-token", CODEX_PROFILES_TOKEN])
        try:
            # Herdr's metadata CLI is silent on success; its exit status is
            # the contract, unlike pane inspection commands that return JSON.
            self.invoke(arguments)
        except PluginError as error:
            print(f"herdr-ai-memory: could not update workstream label for {pane_id!r}: {error}",
                  file=sys.stderr)
            return False
        return True

    def close(self, pane_id: str) -> None:
        """Close one plugin-created pane during rollback.

        Usage example: ``client.close("pane-2")``.
        """
        self.invoke_json(["pane", "close", pane_id])

    def close_workspace(self, workspace_id: str) -> None:
        """Close one explicit workspace; example: ``client.close_workspace("w1")``."""
        self.invoke_json(["workspace", "close", workspace_id])

    def worktree_source(self, repository_root: Path) -> str | Path:
        """Prefer the existing worktree group's parent in this Herdr session."""
        response = self.invoke_json(["workspace", "list"])
        try:
            workspaces = response["result"]["workspaces"]
            for workspace in workspaces:
                membership = workspace.get("worktree") or {}
                if (membership.get("is_linked_worktree") is False
                        and membership.get("checkout_path") == str(repository_root)
                        and membership.get("repo_root") == str(repository_root)):
                    return workspace["workspace_id"]
        except (KeyError, AttributeError, TypeError) as error:
            raise PluginError("Herdr worktree source: expected workspace list") from error

        # Let Herdr find an ungrouped primary workspace by checkout before it
        # creates a parent. The picker may have been opened in a linked worktree.
        return repository_root

    def create_worktree(self, source: str | Path, branch: str) -> WorktreeTarget:
        """Create an unfocused worktree workspace from the parent ID or repository root."""
        source_flag = "--cwd" if isinstance(source, Path) else "--workspace"
        response = self.invoke_json([
            "worktree", "create", source_flag, str(source), "--branch", branch, "--no-focus",
        ])
        return _worktree_target(response)

    def open_worktree(self, source: str | Path, checkout_root: Path) -> WorktreeTarget:
        """Open an existing worktree unfocused from the parent ID or repository root."""
        source_flag = "--cwd" if isinstance(source, Path) else "--workspace"
        response = self.invoke_json([
            "worktree", "open", source_flag, str(source), "--path", str(checkout_root), "--no-focus",
        ])
        return _worktree_target(response)

    def focus_workspace(self, workspace_id: str) -> None:
        """Focus one explicit workspace; example: ``client.focus_workspace("w2")``."""
        self.invoke_json(["workspace", "focus", workspace_id])

    def rename_tab(self, tab_id: str, label: str) -> None:
        """Name current tab after checkout directory.

        Usage example: ``client.rename_tab("tab-1", "app")``.
        """
        self.invoke_json(["tab", "rename", tab_id, label])

    def list_panes(self, workspace_id: str) -> list[dict]:
        """List panes from one explicit workspace.

        Usage example: ``client.list_panes("w1")``.
        """
        response = self.invoke_json(["pane", "list", "--workspace", workspace_id])
        return _pane_list(response)

    def list_all_panes(self) -> list[dict]:
        """List panes across workspaces; example: ``client.list_all_panes()``."""
        return _pane_list(self.invoke_json(["pane", "list"]))

    def process_info(self, pane_id: str) -> dict:
        """Read process identity for one explicit pane.

        Usage example: ``client.process_info("w1:p1")``.
        """
        response = self.invoke_json(["pane", "process-info", "--pane", pane_id])
        try:
            return dict(response["result"]["process_info"])
        except (KeyError, TypeError) as error:
            raise PluginError(f"herdr process-info output {response!r}: expected result.process_info") from error

    def neighbor(self, pane_id: str, direction: str) -> str:
        """Return an adjacent pane ID; example: ``client.neighbor("w1:p2", "left")``."""
        response = self.invoke_json([
            "pane", "neighbor", "--pane", pane_id, "--direction", direction,
        ])
        result = response.get("result")
        if not isinstance(result, dict):
            raise PluginError(f"herdr neighbor output {response!r}: expected result object")
        neighbor = result.get("neighbor", result.get("pane", result))
        # Herdr returns both the source pane_id and the destination's
        # neighbor_pane_id. An explicit null destination means no neighbor.
        pane_id_value = None
        if isinstance(neighbor, dict):
            key = "neighbor_pane_id" if "neighbor_pane_id" in neighbor else "pane_id"
            pane_id_value = neighbor.get(key)
        if isinstance(pane_id_value, str) and pane_id_value and pane_id_value != pane_id:
            return pane_id_value
        raise PluginError(f"herdr neighbor output {response!r}: expected adjacent pane id")

    def interrupt(self, pane_id: str) -> None:
        """Send terminal Ctrl-C to one already certified pane.

        Usage example: ``client.interrupt("w1:p1")``.
        """
        self.invoke(["pane", "send-keys", pane_id, "ctrl+c"])


def _pane_list(response: dict) -> list[dict]:
    try:
        return list(response["result"]["panes"])
    except (KeyError, TypeError) as error:
        raise PluginError(f"herdr pane list output {response!r}: expected result.panes") from error


def _worktree_target(response: dict) -> WorktreeTarget:
    try:
        result = response["result"]
        return WorktreeTarget(
            str(result["workspace"]["workspace_id"]), str(result["tab"]["tab_id"]),
            str(result["root_pane"]["pane_id"]), Path(result["worktree"]["path"]).resolve(strict=True),
        )
    except (KeyError, OSError, TypeError, ValueError) as error:
        expected = "result.workspace.workspace_id, tab.tab_id, root_pane.pane_id, worktree.path"
        raise PluginError(f"herdr worktree output {response!r}: expected {expected}") from error


class LayoutBuilder:
    """Reproduce hdl layout while limiting rollback ownership.

    Usage example: ``LayoutBuilder(client).apply(context, command)``.
    """

    def __init__(self, client: HerdrClient):
        """Inject client that owns pane mutations.

        Usage example: ``LayoutBuilder(HerdrClient("herdr"))``.
        """
        self.client = client

    def apply(self, source_pane: str, tab_id: str, cwd: Path, agent_command: str,
              after_agent_start: Callable[[str], None] = _ignore_agent_pane,
              *, before_agent_start: Callable[[str], None] = _ignore_agent_pane) -> str:
        """Create hdl-equivalent layout; example: ``builder.apply("p1", "t1", cwd, command)``."""
        created: list[str] = []
        process_started = False
        try:
            bottom_pane = self.client.split(source_pane, "down", 0.85, cwd)
            created.append(bottom_pane)
            agent_pane = self.client.split(source_pane, "right", 0.70, cwd)
            created.append(agent_pane)
            before_agent_start(agent_pane)
            self.client.rename_tab(tab_id, cwd.name)
            process_started = True
            self.client.run(agent_pane, agent_command)
            after_agent_start(agent_pane)
            # The launcher may have been called from a checkout subdirectory.
            # Keep editor CWD, restored topology, and recorded checkout aligned.
            self.client.run(source_pane, f"cd {shlex.quote(str(cwd))} && nvim .")
            return agent_pane
        except PluginError:
            if not process_started:
                self._rollback(created)
            raise

    def _rollback(self, created: list[str]) -> None:
        for pane_id in reversed(created):
            try:
                self.client.close(pane_id)
            except PluginError:
                continue


def codex_arguments(agent: str, profiles: CodexProfiles | None, resume_id: str | None,
                    linked_worktree: bool) -> tuple[str, ...]:
    """Return the only native arguments allowed for the recorded Codex launch."""
    if agent != "codex":
        return ()
    if resume_id is not None and not is_codex_session_id(resume_id):
        raise PluginError("Codex resume ID: expected a canonical session UUID")
    arguments = ("resume", resume_id) if resume_id else ()
    if linked_worktree:
        # Native resume through a shared daemon can replay a prior run ID.
        arguments += ("--no-daemon",)
    if profiles and profiles.names:
        arguments += ("-p", profiles.identifier)
    return arguments


def report_launch(client, record, *, previous_profiles: CodexProfiles | None = None) -> None:
    """Publish the workstream with the current profile label when applicable."""
    profiles = record.codex_profiles if record.agent == "codex" else None
    if (profiles and profiles.names) or (previous_profiles and previous_profiles.names):
        client.report_workstream(record.pane_id, record.workstream_name, profiles=profiles or CodexProfiles())
    else:
        client.report_workstream(record.pane_id, record.workstream_name)


def build_agent_command(action: str, name: str, agent: str, fresh: bool = False,
                        workspace: str | None = None, project: str | None = None,
                        project_id: str | None = None, *, linked_worktree: bool = False,
                        codex_profiles: CodexProfiles | None = None,
                        codex_resume_id: str | None = None, or_new: bool = False) -> str:
    """Build shell-safe AI Memory launch with HERDR_AGENT identity.

    Usage example: ``build_agent_command("resume", "feature", "codex")``.
    """
    flag = "--new" if action == "new" else "--workstream"
    # Explicit executable selection also disables the upstream post-run menu.
    argv = ["env", f"HERDR_AGENT={agent}"]
    if codex_resume_id and (agent != "codex" or fresh or action != "resume"):
        raise PluginError("Codex resume ID: expected a Codex resume without Fresh")
    if or_new and (action != "resume" or codex_resume_id or workspace is None
                   or (project is None and project_id is None)):
        raise PluginError("workstream creation on lookup: expected a scoped resume without a native session ID")
    if agent == "codex" and codex_profiles and codex_profiles.home:
        argv.append(f"CODEX_HOME={codex_profiles.home}")
    argv.extend(["ai-memory", "run", "--require-server", "--executable", HARNESS_EXECUTABLES[agent]])
    argv.extend(_launch_scope_arguments(workspace, project, project_id))
    argv.extend([flag, name])
    if or_new:
        argv.append("--or-new")
    if fresh and action == "resume":
        argv.append("--fresh")
    argv.append(agent)
    argv.extend(codex_arguments(agent, codex_profiles, codex_resume_id, linked_worktree))
    return shlex.join(argv)


def _launch_scope_arguments(workspace: str | None, project: str | None, project_id: str | None) -> list[str]:
    argv = []
    if workspace is not None:
        argv.extend(["--workspace", workspace])
    if project_id is not None:
        argv.append(f"--project-id={project_id}")
    elif project is not None:
        argv.extend(["--project", project])
    return argv
