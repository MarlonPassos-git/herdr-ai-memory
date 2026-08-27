"""Canonical AI Memory managed-harness allowlist."""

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


def canonical_harness(value: str) -> str:
    """Return official canonical harness or reject unknown input.

    Usage example: ``canonical_harness("claude-code") == "claude"``.
    """
    canonical = HARNESS_ALIASES.get(value)
    if canonical is None:
        expected = ", ".join(sorted(HARNESS_EXECUTABLES))
        raise PluginError(f"invalid agent {value!r}: expected one of {expected}")
    return canonical

