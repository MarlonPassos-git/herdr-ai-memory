from pathlib import Path
from importlib.machinery import SourceFileLoader
import importlib.util
import tempfile
import unittest


def load_installer():
    """Load executable installer as module for contract tests.

    Usage example: ``installer = load_installer()``.
    """
    root = Path(__file__).resolve().parents[1]
    path = root / "scripts/install-local"
    loader = SourceFileLoader("herdr_ai_memory_installer", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"installer path {root / 'scripts/install-local'}: expected importable Python file")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InstallerTests(unittest.TestCase):
    def test_installer_exposes_launcher_and_picker(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "bin"
            self.assertEqual(installer.install_entrypoints(destination), 0)
            self.assertEqual((destination / "herdr-ai-memory").resolve(), installer.ROOT / "bin/herdr-ai-memory")
            self.assertEqual((destination / "herdr-ai-memory-picker").resolve(), installer.ROOT / "scripts/herdr-ai-memory-picker")
            self.assertEqual((destination / "herdr-ai-memory-close-workspace").resolve(),
                             installer.ROOT / "scripts/herdr-ai-memory-close-workspace")

    def test_entrypoint_link_is_idempotent_and_never_overwrites(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.touch()
            destination = root / "bin/tool"
            self.assertEqual(installer.install_entrypoint(source, destination), 0)
            self.assertEqual(destination.resolve(), source)
            self.assertEqual(installer.install_entrypoint(source, destination), 0)
            destination.unlink()
            destination.write_text("owned")
            self.assertEqual(installer.install_entrypoint(source, destination), 1)
