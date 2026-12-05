#!/usr/bin/env python3
"""Run opt-in end-to-end scenarios against real Herdr and AI Memory.

The implementation lives in the ``e2e`` package; see docs/e2e.md.

Usage examples:
    python3 scripts/run_e2e.py build
    python3 scripts/run_e2e.py list
    python3 scripts/run_e2e.py doctor
    python3 scripts/run_e2e.py switch-agent --sandbox native
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from e2e.cli import main  # noqa: E402 - The script adds the repo root to sys.path.

if __name__ == "__main__":
    raise SystemExit(main())
