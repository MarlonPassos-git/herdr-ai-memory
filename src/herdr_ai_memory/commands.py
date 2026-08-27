"""Build and execute Herdr commands with rollback-aware layout changes."""

from collections.abc import Callable
import json
from pathlib import Path
import shlex
import subprocess

from .errors import PluginError

CommandExecutor = Callable[..., subprocess.CompletedProcess[str]]


class HerdrClient:
    """Call Herdr CLI through an injected process boundary.

    Usage example: ``HerdrClient("herdr").focus("pane-1")``.
    """

    def __init__(self, executable: str, executor: CommandExecutor = subprocess.run):
        """Inject Herdr executable and subprocess boundary.

        Usage example: ``HerdrClient("herdr", subprocess.run)``.
        """
        self.executable = executable
        self.executor = executor

    def invoke(self, arguments: list[str]) -> subprocess.CompletedProcess[str]:
        """Run one command that may have no successful output.

        Usage example: ``client.invoke(["pane", "run", "p1", "nvim ."])``.
        """
        result = self.executor(
            [self.executable, *arguments], check=False, capture_output=True, text=True,
        )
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
            return json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise PluginError(f"herdr output {result.stdout!r}: expected JSON object") from error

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

    def close(self, pane_id: str) -> None:
        """Close one plugin-created pane during rollback.

        Usage example: ``client.close("pane-2")``.
        """
        self.invoke_json(["pane", "close", pane_id])

    def rename_tab(self, tab_id: str, label: str) -> None:
        """Name current tab after checkout directory.

        Usage example: ``client.rename_tab("tab-1", "app")``.
        """
        self.invoke_json(["tab", "rename", tab_id, label])


class LayoutBuilder:
    """Reproduce hdl layout while limiting rollback ownership.

    Usage example: ``LayoutBuilder(client).apply(context, command)``.
    """

    def __init__(self, client: HerdrClient):
        """Inject client that owns pane mutations.

        Usage example: ``LayoutBuilder(HerdrClient("herdr"))``.
        """
        self.client = client

    def apply(self, source_pane: str, tab_id: str, cwd: Path, agent_command: str) -> None:
        """Create 85/15 then 70/30 layout and start editor/agent.

        Usage example: ``builder.apply("p1", "t1", Path.cwd(), "ai-memory run codex")``.
        """
        created: list[str] = []
        process_started = False
        try:
            bottom_pane = self.client.split(source_pane, "down", 0.85, cwd)
            created.append(bottom_pane)
            agent_pane = self.client.split(source_pane, "right", 0.70, cwd)
            created.append(agent_pane)
            self.client.rename_tab(tab_id, cwd.name)
            process_started = True
            self.client.run(agent_pane, agent_command)
            self.client.run(source_pane, "nvim .")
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


def build_agent_command(action: str, name: str, agent: str) -> str:
    """Build shell-safe AI Memory launch with HERDR_AGENT identity.

    Usage example: ``build_agent_command("resume", "feature", "codex")``.
    """
    flag = "--new" if action == "new" else "--workstream"
    argv = ["env", f"HERDR_AGENT={agent}", "ai-memory", "run", flag, name, agent]
    return shlex.join(argv)
