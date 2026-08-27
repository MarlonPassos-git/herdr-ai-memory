from pathlib import Path
import tempfile
import unittest

from herdr_ai_memory.config import DEFAULT_DATABASE_PATH, ensure_config, load_config
from herdr_ai_memory.errors import PluginError


class ConfigTests(unittest.TestCase):
    def test_default_is_created_only_when_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested/config.toml"
            ensure_config(path)
            self.assertIn(str(DEFAULT_DATABASE_PATH), path.read_text())
            path.write_text('database_path = "/custom.sqlite"\n')
            ensure_config(path)
            self.assertEqual(load_config(path).database_path, Path("/custom.sqlite"))

    def test_invalid_database_path_reports_expected_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("database_path = 42\n")
            with self.assertRaisesRegex(PluginError, "expected non-empty string"):
                load_config(path)

