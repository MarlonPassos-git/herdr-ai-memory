import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from herdr_ai_memory.app import launch_popup
from herdr_ai_memory.bootstrap import launch_terminal
from herdr_ai_memory.errors import PluginError
from herdr_ai_memory.registry import LaunchRecord, LaunchRegistry
from herdr_ai_memory.sessions import automatic_session_name


class BootstrapCLI:
    def __init__(self, checkout, running=True):
        self.checkout = checkout
        self.session = automatic_session_name(checkout)
        self.socket = str(checkout / 'herdr.sock')
        self.running = running
        self.calls = []
        self.failure_prefix = None
        self.timeout = False
        self.panes = [{"workspace_id": "w1", "tab_id": "w1:t1", "pane_id": "w1:p1", "cwd": str(checkout)}]

    def __call__(self, command, **options):
        self.calls.append((command, options))
        arguments = command[1:]
        if self.failure_prefix and arguments[:len(self.failure_prefix)] == self.failure_prefix:
            if self.timeout:
                raise subprocess.TimeoutExpired(command, options.get('timeout', 10))
            return subprocess.CompletedProcess(command, 1, '', 'CLI failed')
        if arguments == ['session', 'list', '--json']:
            result = {"sessions": [{"name": self.session, "socket_path": self.socket, "running": self.running}]}
        elif arguments[:2] == ['plugin', 'log']:
            result = {"result": {"logs": [{"event": "startup", "status": "succeeded"}]}}
        elif arguments[:2] == ['pane', 'list']:
            result = {"result": {"panes": self.panes}}
        elif arguments[:2] == ['pane', 'process-info']:
            result = {"result": {"process_info": {"shell_pid": 12, "foreground_process_group_id": 12,
                                                   "foreground_processes": [{"pid": 12}]}}}
        else:
            result = {"result": {}}
        return subprocess.CompletedProcess(command, 0, json.dumps(result), '')

    def spawn(self, command, **options):
        self.calls.append((command, options))
        self.running = True
        return Mock(poll=Mock(return_value=None))


class BootstrapTests(unittest.TestCase):
    def fixtures(self, directory, running=True):
        root = Path(directory)
        (root / 'config.toml').write_text(f'database_path = "{root / "memory.sqlite"}"\n')
        (root / 'memory.sqlite').touch()
        return root, BootstrapCLI(root, running)

    def run_launcher(self, root, cli, agent='codex'):
        with patch('herdr_ai_memory.bootstrap.plugin_config_dir', return_value=root), \
             patch('herdr_ai_memory.bootstrap.require_executables'), \
             patch('herdr_ai_memory.app._picker_harnesses', return_value=(('codex',), 'codex')), \
             patch('herdr_ai_memory.bootstrap.resolve_checkout_root', return_value=root), \
             patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True):
            return launch_terminal('herdr', root, agent,
                                   {'HERDR_SOCKET_PATH': '/wrong.sock', 'HERDR_SESSION': 'wrong',
                                    'AI_MEMORY_SERVER_URL': 'http://memory.test'}, cli, cli.spawn)

    def test_first_call_opens_real_plugin_popup_once_and_repeated_call_only_attaches(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            self.assertEqual(self.run_launcher(root, cli), 0)
            self.assertEqual(self.run_launcher(root, cli, 'claude'), 0)
            popups = [call for call in cli.calls if call[0][1:4] == ['plugin', 'pane', 'open']]
            attaches = [call for call in cli.calls if call[0][1:2] == ['--session']]
            self.assertEqual(len(popups), 1)
            self.assertEqual(len(attaches), 2)
            self.assertIn('HERDR_AI_MEMORY_SOURCE_PANE=w1:p1', popups[0][0])
            self.assertEqual(attaches[-1][0], ['herdr', '--session', cli.session])
            self.assertEqual(attaches[-1][1]['env']['HERDR_SOCKET_PATH'], cli.socket)
            self.assertEqual(attaches[-1][1]['env']['AI_MEMORY_SERVER_URL'], 'http://memory.test')
            self.assertNotIn('HERDR_ENV', attaches[-1][1]['env'])
            self.assertFalse(any('ai-memory' == item for command, _ in cli.calls for item in command))

    def test_existing_launch_reconnects_without_picker_or_implicit_agent_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            LaunchRegistry(root / 'launches.json').save(LaunchRecord(
                'feature', 'codex', 'w1', 'w1:p1', str(root), herdr_session=cli.socket))
            self.assertEqual(self.run_launcher(root, cli, 'claude'), 0)
            self.assertFalse(any(command[1:3] == ['plugin', 'pane'] for command, _ in cli.calls))
            self.assertFalse(any(command[1:3] == ['pane', 'run'] for command, _ in cli.calls))

    def test_cold_server_start_uses_explicit_session_and_removes_inherited_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory, running=False)
            self.run_launcher(root, cli)
            starts = [call for call in cli.calls if call[0][-1] == 'server']
            self.assertEqual(len(starts), 1)
            command, options = starts[0]
            self.assertEqual(command, ['herdr', '--session', cli.session, 'server'])
            self.assertNotIn('HERDR_SOCKET_PATH', options['env'])
            self.assertTrue(options['start_new_session'])

    def test_legacy_record_without_live_run_cannot_be_adopted(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            old = LaunchRecord('feature', 'codex', 'w1', 'w1:p1', str(root))
            registry = LaunchRegistry(root / 'launches.json')
            registry.save(old)
            with patch('herdr_ai_memory.bootstrap.WorkstreamRepository',
                       return_value=Mock(active_for_checkout=Mock(return_value=[]))):
                with self.assertRaisesRegex(PluginError, 'legacy launch'):
                    self.run_launcher(root, cli)
            self.assertEqual(registry.all(), [old])
            self.assertFalse(any(command[1:2] == ['--session'] for command, _ in cli.calls))

    def test_noninteractive_bootstrap_fails_before_discovery(self):
        runner = Mock()
        with patch('sys.stdin.isatty', return_value=False):
            with self.assertRaisesRegex(PluginError, 'interactive terminal'):
                launch_terminal('herdr', Path.cwd(), None, {}, runner)
        runner.assert_not_called()

    def test_pane_cli_failure_or_timeout_never_mutates_existing_launch(self):
        for timeout in (False, True):
            with self.subTest(timeout=timeout), tempfile.TemporaryDirectory() as directory:
                root, cli = self.fixtures(directory)
                record = LaunchRecord('feature', 'codex', 'w1', 'w1:p1', str(root),
                                      herdr_session=cli.socket)
                registry = LaunchRegistry(root / 'launches.json')
                registry.save(record)
                cli.failure_prefix, cli.timeout = ['pane', 'list'], timeout
                with self.assertRaisesRegex(PluginError, 'Herdr command|herdr command'):
                    self.run_launcher(root, cli)
                self.assertEqual(registry.all(), [record])
                self.assertFalse(any(command[1:3] in (['pane', 'run'], ['pane', 'close'],
                                                      ['server', 'stop']) for command, _ in cli.calls))

    def test_readiness_timeout_stops_before_workspace_mutations(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            with patch('herdr_ai_memory.bootstrap.STARTUP_TIMEOUT', 0):
                with self.assertRaisesRegex(PluginError, 'workspace readiness timed out'):
                    self.run_launcher(root, cli)
            self.assertFalse(any(command[1:3] == ['workspace', 'create'] for command, _ in cli.calls))

    def test_attach_failure_preserves_pending_picker_and_retries_without_duplication(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            cli.failure_prefix = ['--session']
            with self.assertRaisesRegex(PluginError, 'attach.*retry to reconnect'):
                self.run_launcher(root, cli)
            cli.failure_prefix = None
            self.assertEqual(self.run_launcher(root, cli), 0)
            self.assertEqual(sum(command[1:4] == ['plugin', 'pane', 'open'] for command, _ in cli.calls), 1)
            self.assertFalse(any(command[-2:] == ['server', 'stop'] for command, _ in cli.calls))

    def test_unmanaged_layout_and_cli_failure_preserve_existing_work(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            cli.panes.append({**cli.panes[0], 'pane_id': 'w1:p2'})
            with self.assertRaisesRegex(PluginError, 'one checkout shell pane'):
                self.run_launcher(root, cli)
            self.assertFalse(any(command[1:3] in (['pane', 'run'], ['pane', 'close']) for command, _ in cli.calls))

    def test_missing_and_partial_pane_context_take_different_routes(self):
        with patch('herdr_ai_memory.bootstrap.launch_terminal', return_value=0) as external:
            self.assertEqual(launch_popup([], {}), 0)
            self.assertEqual(launch_popup([], {'HERDR_PANE_ID': 'w1:p1'}), 1)
        external.assert_called_once()
