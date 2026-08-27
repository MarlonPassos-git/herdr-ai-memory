#!/usr/bin/env python3
"""Run complete project test suite.

Usage example: ``python scripts/run_tests.py``.
"""

from pathlib import Path
import importlib.util
import sys
import unittest


def main() -> int:
    """Discover tests and return shell-compatible status.

    Usage example: ``raise SystemExit(main())``.
    """
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "src"))
    suite = unittest.TestSuite()
    for index, test_path in enumerate(sorted((root / "__tests__").glob("*.spec.py"))):
        spec = importlib.util.spec_from_file_location(f"herdr_ai_memory_test_{index}", test_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"test path {test_path}: expected importable Python file")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
