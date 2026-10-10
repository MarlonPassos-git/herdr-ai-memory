"""Identify Herdr servers using the official session list and socket precedence."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess

from .errors import PluginError


@dataclass(frozen=True)
class HerdrSession:
    """A stable server identity; local pane IDs only have meaning within it."""

    name: str
    socket_path: str

    def environment(self, inherited: dict[str, str]) -> dict[str, str]:
        """Retarget the CLI while preserving agent and AI Memory configuration."""
        return {**inherited, "HERDR_SESSION": self.name,
                "HERDR_SOCKET_PATH": self.socket_path}


def list_sessions(herdr: str, environment: dict[str, str], runner=subprocess.run) -> list[dict]:
    """Read local session identities without contacting or starting a server."""
    try:
        result = runner([herdr, "session", "list", "--json"], env=environment,
                        check=False, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PluginError(f"Herdr session discovery failed: {error}") from error
    if result.returncode != 0:
        raise PluginError(f"Herdr session discovery failed: {result.stderr.strip()}")
    try:
        rows = json.loads(result.stdout)["sessions"]
        if not isinstance(rows, list):
            raise ValueError("expected sessions array")
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                    or not row["name"] or not isinstance(row.get("socket_path"), str)
                    or not Path(row["socket_path"]).is_absolute()
                    or not isinstance(row.get("running"), bool)):
                raise ValueError(f"invalid session row {row!r}")
        return rows
    except (KeyError, TypeError, ValueError) as error:
        raise PluginError(f"Herdr session list: expected named sessions with socket paths: {error}") from error


def session_context(herdr: str, environment: dict[str, str], runner=subprocess.run) -> HerdrSession:
    """Resolve a pane/hook server, giving HERDR_SOCKET_PATH precedence."""
    socket_path = environment.get("HERDR_SOCKET_PATH")
    name = environment.get("HERDR_SESSION") or "default"
    if socket_path:
        if not Path(socket_path).is_absolute():
            raise PluginError(f"HERDR_SOCKET_PATH {socket_path!r}: expected absolute API socket path")
        return HerdrSession(name, str(Path(socket_path).resolve()))
    rows = list_sessions(herdr, environment, runner)
    matches = [row for row in rows if row["name"] == name]
    if len(matches) != 1:
        raise PluginError(
            f"Herdr session context {(socket_path, name)!r}: expected exactly one local server",
        )
    return session_from_row(matches[0])


def session_from_row(row: dict) -> HerdrSession:
    """Canonicalize an identity returned by Herdr session list."""
    return HerdrSession(row["name"], str(Path(row["socket_path"]).resolve()))


def automatic_session_name(checkout: Path) -> str:
    """Distinguish worktrees and homonymous directories by canonical checkout."""
    root = checkout.resolve(strict=True)
    label = re.sub(r"[^a-z0-9_-]", "-", root.name.lower())[:24].strip("-") or "checkout"
    digest = hashlib.sha256(str(root).encode()).hexdigest()[:16]
    return f"ai-memory-{label}-{digest}"


def checkout_lock_path(config_dir: Path, checkout: Path) -> Path:
    """Use the same checkout lock for bootstrap, launch, and lifecycle actions."""
    digest = hashlib.sha256(str(checkout.resolve()).encode()).hexdigest()
    return config_dir / "locks" / f"checkout-{digest}.lock"
