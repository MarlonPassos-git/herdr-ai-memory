import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.processes import ProcfsInspector


def wait_for_process_argv(inspector, pid):
    """Wait until exec publishes observable argv for the test-owned child."""
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        snapshot = inspector.snapshot(pid)
        if snapshot is not None and snapshot.argv:
            return snapshot
        time.sleep(0.001)
    return inspector.snapshot(pid)


class ProcessIntegrationTests(unittest.TestCase):
    def test_live_process_with_a_removed_checkout_cannot_be_treated_as_exited(self):
        inspector = ProcfsInspector()
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / "checkout"
            checkout.mkdir()
            with subprocess.Popen(["sleep", "30"], cwd=checkout) as process:
                try:
                    snapshot = wait_for_process_argv(inspector, process.pid)
                    self.assertEqual(snapshot.cwd, checkout)
                    checkout.rmdir()

                    self.assertTrue(inspector.is_running(process.pid, snapshot.start_ticks))
                    with self.assertRaises(PluginError) as failure:
                        inspector.snapshot(process.pid)
                    self.assertEqual(failure.exception.code, "procfs_identity_unavailable")
                finally:
                    process.terminate()
                process.wait(timeout=2)
                self.assertIsNone(inspector.snapshot(process.pid))

    def test_procfs_identity_and_signal_are_limited_to_test_owned_group(self):
        process = subprocess.Popen(["sleep", "30"], cwd=Path.cwd(), start_new_session=True)
        inspector = ProcfsInspector()
        try:
            snapshot = wait_for_process_argv(inspector, process.pid)
            self.assertEqual((snapshot.pid, snapshot.process_group), (process.pid, process.pid))
            self.assertEqual(snapshot.argv, ("sleep", "30"))
            self.assertTrue(inspector.descends_from(process.pid, process.pid))
            inspector.signal_group(snapshot.process_group, signal.SIGTERM)
            self.assertEqual(process.wait(timeout=2), -signal.SIGTERM)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=2)
