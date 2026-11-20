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
        self.sessions = None
        self.pick = None
        self.cancel_selection = False
        self.startup_failed = False
        self.panes = [{"workspace_id": "w1", "tab_id": "w1:t1", "pane_id": "w1:p1", "cwd": str(checkout)}]

    def __call__(self, command, **options):
        self.calls.append((command, options))
        arguments = command[1:]
        if command[0] == 'fzf':
            if self.cancel_selection:
                return subprocess.CompletedProcess(command, 130, '', '')
            lines = options['input'].splitlines()
            selected = next((line for line in lines if line.split('\t')[0] == self.pick), lines[0])
            return subprocess.CompletedProcess(command, 0, selected + '\n', '')
        if self.failure_prefix and arguments[:len(self.failure_prefix)] == self.failure_prefix:
            if self.timeout:
                raise subprocess.TimeoutExpired(command, options.get('timeout', 10))
            return subprocess.CompletedProcess(command, 1, '', 'CLI failed')
        if arguments == ['session', 'list', '--json']:
            result = {"sessions": self.sessions if self.sessions is not None else [
                {"name": self.session, "socket_path": self.socket, "running": self.running}]}
        elif arguments[:2] == ['plugin', 'log']:
            result = {"result": {"logs": [{"event": "startup",
                                          "status": "failed" if self.startup_failed else "succeeded",
                                          "stderr": "pane is busy" if self.startup_failed else ""}]}}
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
        if self.sessions is not None:
            name = command[2]
            matches = [row for row in self.sessions if row['name'] == name]
            if matches:
                matches[0]['running'] = True
            else:
                self.sessions.append({'name': name, 'socket_path': str(self.checkout / name / 'herdr.sock'),
                                      'running': True})
        return Mock(poll=Mock(return_value=None))


class BootstrapTests(unittest.TestCase):
    def fixtures(self, directory, running=True):
        root = Path(directory)
        (root / 'config.toml').write_text(f'database_path = "{root / "memory.sqlite"}"\n')
        (root / 'memory.sqlite').touch()
        return root, BootstrapCLI(root, running)

    def run_launcher(self, root, cli, agent='codex', **options):
        with patch('herdr_ai_memory.bootstrap.plugin_config_dir', return_value=root), \
             patch('herdr_ai_memory.bootstrap.require_executables'), \
             patch('herdr_ai_memory.app._picker_harnesses', return_value=(('codex',), 'codex')), \
             patch('herdr_ai_memory.bootstrap.resolve_checkout_root', return_value=root), \
             patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True):
            return launch_terminal('herdr', root, agent,
                                   {'HERDR_SOCKET_PATH': '/wrong.sock', 'HERDR_SESSION': 'wrong',
                                    'AI_MEMORY_SERVER_URL': 'http://memory.test'}, cli, cli.spawn, **options)

    def test_another_checkout_reuses_the_only_running_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            cli.sessions = [{'name': 'pessoal', 'socket_path': str(root / 'pessoal.sock'), 'running': True},
                            {'name': 'old', 'socket_path': str(root / 'old.sock'), 'running': False}]
            self.assertEqual(self.run_launcher(root, cli), 0)
            self.assertIn(['herdr', '--session', 'pessoal'], [command for command, _ in cli.calls])
            self.assertFalse(any(command[-1] == 'server' for command, _ in cli.calls))
            popup = next(options for command, options in cli.calls if command[1:4] == ['plugin', 'pane', 'open'])
            self.assertEqual(popup['env']['HERDR_SESSION'], 'pessoal')

    def test_first_launch_uses_default_instead_of_creating_a_checkout_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            cli.sessions = []
            self.assertEqual(self.run_launcher(root, cli), 0)
            self.assertIn(['herdr', '--session', 'default', 'server'], [command for command, _ in cli.calls])

    def test_explicit_new_session_creates_a_named_server(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            cli.sessions = [{'name': cli.session, 'socket_path': cli.socket, 'running': True}]
            self.assertEqual(self.run_launcher(root, cli, new_session='experimento'), 0)
            self.assertIn(['herdr', '--session', 'experimento', 'server'], [command for command, _ in cli.calls])
            self.assertTrue(cli.sessions[0]['running'])

    def test_invalid_or_existing_new_session_is_refused_before_starting(self):
        for name in ('../other', '', '.', 'two words', 'x' * 65, 'existing'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root, cli = self.fixtures(directory)
                cli.sessions = [{'name': 'existing', 'socket_path': cli.socket, 'running': True}]
                with self.assertRaisesRegex(PluginError, 'new session name'):
                    self.run_launcher(root, cli, new_session=name)
                self.assertFalse(any(command[-1] == 'server' for command, _ in cli.calls))

    def test_session_selector_explains_state_and_work_and_routes_by_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            stopped = str(root / 'stopped.sock')
            old_name = 'ai-memory-clash_bases-9b33c865d6b442dc'
            cli.sessions = [{'name': 'pessoal', 'socket_path': cli.socket, 'running': True},
                            {'name': old_name, 'socket_path': stopped, 'running': False}]
            registry = LaunchRegistry(root / 'launches.json')
            registry.save(LaunchRecord('chrome_e', 'codex', 'w1', 'w1:p1', str(root), herdr_session=stopped))
            cli.pick = stopped
            self.assertEqual(self.run_launcher(root, cli), 0)
            selection = next(options for command, options in cli.calls if command[0] == 'fzf')
            self.assertIn('clash_bases [9b33c865] | stopped | chrome_e', selection['input'])
            self.assertIn('pessoal | running', selection['input'])
            self.assertIn(['herdr', '--session', old_name, 'server'], [command for command, _ in cli.calls])
            self.assertEqual(registry.all()[0].herdr_session, stopped)

    def test_workspace_selector_shows_workstream_agent_and_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            registry = LaunchRegistry(root / 'launches.json')
            for workspace, name, agent in [('w1', 'footer', 'codex'), ('w7', 'chrome_e', 'claude')]:
                registry.save(LaunchRecord(name, agent, workspace, workspace + ':p1', str(root),
                                          herdr_session=cli.socket))
            cli.panes.append({**cli.panes[0], 'workspace_id': 'w7', 'pane_id': 'w7:p1'})
            cli.pick = 'w7'
            self.assertEqual(self.run_launcher(root, cli), 0)
            command, options = next(call for call in cli.calls if call[0][0] == 'fzf')
            self.assertIn('w1\tfooter (codex) [w1]', options['input'])
            self.assertIn('w7\tchrome_e (claude) [w7]', options['input'])
            self.assertTrue(any('Session: ' + cli.session in argument for argument in command))
            self.assertIn(['herdr', 'workspace', 'focus', 'w7'], [command for command, _ in cli.calls])

    def test_canceled_session_choice_preserves_records_and_never_starts_a_server(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            cli.sessions = [{'name': 'first', 'socket_path': cli.socket, 'running': True},
                            {'name': 'second', 'socket_path': str(root / 'second.sock'), 'running': True}]
            registry = LaunchRegistry(root / 'launches.json')
            record = LaunchRecord('footer', 'codex', 'w1', 'w1:p1', str(root), herdr_session=cli.socket)
            registry.save(record)
            cli.cancel_selection = True
            with self.assertRaisesRegex(PluginError, 'selection canceled'):
                self.run_launcher(root, cli)
            self.assertEqual(registry.all(), [record])
            self.assertFalse(any(command[-1] == 'server' or command[1:2] == ['--session']
                                 for command, _ in cli.calls))

    def test_named_session_can_be_selected_without_prompt_and_unknown_name_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory)
            cli.sessions = [{'name': 'first', 'socket_path': cli.socket, 'running': True},
                            {'name': 'second', 'socket_path': str(root / 'second.sock'), 'running': True}]
            self.assertEqual(self.run_launcher(root, cli, session_name='second'), 0)
            self.assertFalse(any(command[0] == 'fzf' for command, _ in cli.calls))
            self.assertIn(['herdr', '--session', 'second'], [command for command, _ in cli.calls])
            with self.assertRaisesRegex(PluginError, 'expected an existing session'):
                self.run_launcher(root, cli, session_name='missing')

    def test_session_flags_are_forwarded_and_cannot_nest_a_session_inside_herdr(self):
        with patch('herdr_ai_memory.bootstrap.launch_terminal', return_value=0) as external:
            self.assertEqual(launch_popup(['--new-session', 'pessoal'], {}), 0)
            self.assertEqual(external.call_args.kwargs['new_session'], 'pessoal')
            self.assertEqual(launch_popup(['--session', 'pessoal'], {'HERDR_ENV': '1'}), 1)
            external.assert_called_once()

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

    def test_failed_startup_can_reconnect_on_retry_without_another_server_or_picker(self):
        with tempfile.TemporaryDirectory() as directory:
            root, cli = self.fixtures(directory, running=False)
            record = LaunchRecord('feature', 'codex', 'w1', 'w1:p1', str(root), herdr_session=cli.socket)
            registry = LaunchRegistry(root / 'launches.json')
            registry.save(record)
            cli.startup_failed = True
            with self.assertRaisesRegex(PluginError, 'server is still running.*Retry'):
                self.run_launcher(root, cli)
            self.assertEqual(self.run_launcher(root, cli), 0)
            self.assertEqual(registry.all(), [record])
            self.assertEqual(sum(command[-1] == 'server' for command, _ in cli.calls), 1)
            self.assertFalse(any(command[1:3] == ['plugin', 'pane'] for command, _ in cli.calls))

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
