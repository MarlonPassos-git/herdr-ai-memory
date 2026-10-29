"""Paths and pinned versions shared by the E2E package."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "marlonpassos.herdr-ai-memory"
DEFAULT_IMAGE = "herdr-ai-memory-e2e:local"
DEFAULT_HERDR_VERSION = "0.8.2"
DEFAULT_AI_MEMORY_VERSION = "2.6.2"
BASE_ENV_KEYS = ("PATH", "TERM", "LANG", "LC_ALL", "SHELL")
