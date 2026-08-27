from pathlib import Path
import os
import signal
import subprocess
import unittest

from herdr_ai_memory.processes import ProcfsInspector


class ProcessIntegrationTests(unittest.TestCase):
    def test_procfs_identity_and_signal_are_limited_to_test_owned_group(self):
        process = subprocess.Popen(["sleep", "30"], cwd=Path.cwd(), start_new_session=True)
        inspector = ProcfsInspector()
        try:
            snapshot = inspector.snapshot(process.pid)
            self.assertEqual((snapshot.pid, snapshot.process_group), (process.pid, process.pid))
            self.assertEqual(snapshot.argv, ("sleep", "30"))
            self.assertTrue(inspector.descends_from(process.pid, process.pid))
            inspector.signal_group(snapshot.process_group, signal.SIGTERM)
            self.assertEqual(process.wait(timeout=2), -signal.SIGTERM)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=2)
