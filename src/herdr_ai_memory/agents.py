"""Canonical AI Memory managed-harness allowlist."""

from collections.abc import Callable
import shutil

from .errors import PluginError

HARNESS_ALIASES = {
    "claude": "claude", "claude-code": "claude",
    "codex": "codex", "opencode": "opencode", "open-code": "opencode",
    "pi": "pi", "crush": "crush", "omp": "omp", "oh-my-pi": "omp",
    "kimi": "kimi", "kimi-code": "kimi", "kimi-cli": "kimi",
    "command-code": "command-code", "commandcode": "command-code", "cmdc": "command-code", "cmd": "command-code",
    "kiro": "kiro", "kiro-cli": "kiro", "grok": "grok", "grok-build": "grok",
    "antigravity": "antigravity", "antigravity-cli": "antigravity", "agy": "antigravity",
}

HARNESS_EXECUTABLES = {
    "claude": "claude", "codex": "codex", "opencode": "opencode", "pi": "pi",
    "crush": "crush", "omp": "omp", "kimi": "kimi", "command-code": "command-code",
    "kiro": "kiro-cli", "grok": "grok", "antigravity": "agy",
}

HARNESS_LABELS = {
    "claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode",
    "pi": "Pi", "crush": "Crush", "omp": "Oh My Pi", "kimi": "Kimi Code",
    "command-code": "Command Code", "kiro": "Kiro CLI", "grok": "Grok Build",
    "antigravity": "Antigravity",
}

HARNESS_AGENT_KINDS = {
    "claude": "claude-code", "codex": "codex", "opencode": "open-code",
    "pi": "pi", "crush": "crush", "omp": "omp", "kimi": "kimi-code",
    "command-code": "command-code", "kiro": "kiro-cli", "grok": "grok",
    "antigravity": "antigravity-cli",
}


def canonical_harness(value: str) -> str:
    """Return official canonical harness or reject unknown input.

    Usage example: ``canonical_harness("claude-code") == "claude"``.
    """
    canonical = HARNESS_ALIASES.get(value)
    if canonical is None:
        expected = ", ".join(sorted(HARNESS_EXECUTABLES))
        raise PluginError(f"invalid agent {value!r}: expected one of {expected}")
    return canonical


def resolve_picker_harnesses(
    configured: tuple[str, ...], default: str, preferred: str | None = None,
    auto_detect: bool = True, finder: Callable[[str], str | None] = shutil.which,
) -> tuple[str, ...]:
    """Return launchable picker harnesses; example: ``resolve_picker_harnesses((), "codex")``."""
    candidates = configured or (tuple(HARNESS_EXECUTABLES) if auto_detect else (default,))
    if preferred is not None and configured and preferred not in candidates:
        raise PluginError(f"preferred agent {preferred!r}: expected member of configured agents {configured!r}")
    if preferred is not None and not configured and preferred not in candidates:
        candidates = (preferred, *candidates)
    available = tuple(agent for agent in candidates if finder(HARNESS_EXECUTABLES[agent]))
    if available:
        return available
    executables = [HARNESS_EXECUTABLES[agent] for agent in candidates]
    raise PluginError(f"agent executables {executables!r}: expected at least one command on PATH")


def harness_label(agent: str) -> str:
    """Return stable picker label; example: ``harness_label("codex") == "Codex"``."""
    try:
        return HARNESS_LABELS[agent]
    except KeyError as error:
        raise PluginError(f"invalid agent {agent!r}: expected supported picker harness") from error


def harness_name(value: str) -> str:
    """Return the plugin harness name for a value, tolerating unknown agents.

    Usage example: ``harness_name("open-code") == "opencode"``.
    """
    try:
        return canonical_harness(value)
    except PluginError:
        return value


def agent_kind(value: str) -> str:
    """Return the AI Memory agent kind for a harness or alias.

    Usage example: ``agent_kind("opencode") == "open-code"``.
    """
    harness = harness_name(value)
    return HARNESS_AGENT_KINDS.get(harness, harness)
