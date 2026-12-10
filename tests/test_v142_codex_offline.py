import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agenthub_ext import discovery
from agenthub_workers.adapters.codex import CodexExecAdapter
from personal.workers import codex_bridge

class CodexOfflineTests(unittest.TestCase):
    def adapter(self, root):
        return CodexExecAdapter({'executable':'codex', 'model':'economy-model', 'reasoning_effort':'low'}, None, root)

    def test_argv_includes_model_and_reasoning_for_new_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = self.adapter(tmp)
            for session in (None, 'session-1'):
                argv = adapter.build_argv({'prompt':'do task'}, tmp, session)
                self.assertIn('economy-model', argv)
                self.assertIn('model_reasoning_effort="low"', argv)
                self.assertIn('-c', argv)

    def test_missing_model_or_effort_blocks_before_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = {'enabled': True, 'subscription_status': 'available', 'executable': 'codex'}
            for extra in ({}, {'model': 'economy-model'}, {'reasoning_effort': 'low'}):
                adapter = CodexExecAdapter({**base, **extra}, None, tmp)
                self.assertEqual(adapter._project_gate()[0], 'CODEX_MODEL_CONFIGURATION_REQUIRED')

    def test_unreported_model_is_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = self.adapter(tmp)
            events = [{'type':'thread.started','thread_id':'t'}, {'type':'item.completed','item':{'type':'agent_message','text':'ok'}}, {'type':'turn.completed','usage':{}}]
            result = adapter._parse_stdout('\n'.join(json.dumps(e) for e in events) + '\n', '', 0, {})
            self.assertEqual(result['model_id'], 'UNKNOWN')
            self.assertEqual(result['client_report']['requested_model'], 'economy-model')
            self.assertEqual(result['client_report']['reported_model'], 'UNKNOWN')

    def test_auth_probe_distinguishes_oauth_and_api_key(self):
        for text, method, billing in [('Logged in using ChatGPT', 'chatgpt_oauth', 'chatgpt_account'), ('API key configured', 'api_key', 'api')]:
            with self.subTest(method=method):
                auth = discovery.parse_codex_auth_status(0, text)
                self.assertEqual(auth['auth_status'], 'LOGGED_IN')
                self.assertEqual(auth['auth_method'], method)
                self.assertEqual(auth['billing_source'], billing)
                self.assertEqual(auth['subscription_status'], 'UNKNOWN')

    def test_auth_failure_cannot_be_rescued_by_output(self):
        self.assertNotEqual(discovery.parse_codex_auth_status(1, 'Logged in using ChatGPT')['auth_status'], 'LOGGED_IN')

    def test_runtime_probe_does_not_claim_execution_verified(self):
        with patch.object(codex_bridge, '_capability_path', return_value=Path('missing-capability-snapshot.json')):
            capability = codex_bridge._load_capability(False, 'codex')
        self.assertFalse(capability['entry']['verified']['execute'])

    def test_auth_state_stays_unverified_without_invoking_cli(self):
        with patch.object(Path, 'is_file', return_value=True), patch.object(
            codex_bridge.subprocess, 'run') as run:
            result = codex_bridge._auth_state_unverified('fake-codex')
        run.assert_not_called()
        self.assertEqual(result['auth_status'], 'UNVERIFIED')
        self.assertEqual(result['reason'], 'CLI_AUTH_NOT_INSPECTED')

    def test_discovery_does_not_probe_codex_authentication(self):
        with patch.object(discovery, 'codex_executable', return_value='fake-codex'), \
             patch.object(discovery, 'sha256_file', return_value='a' * 64), \
             patch.object(discovery, 'run', side_effect=[
                 {'command': ['fake-codex', '--version'], 'stdout': 'codex 1.2.3',
                  'stderr': '', 'exit_code': 0, 'duration_seconds': 0.01},
                 {'command': ['fake-codex', 'exec', '--help'], 'stdout': 'codex exec --help',
                  'stderr': '', 'exit_code': 0, 'duration_seconds': 0.01},
             ]) as run:
            result = discovery.discover_codex()
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands, [['fake-codex', '--version'],
                                    ['fake-codex', 'exec', '--help']])
        self.assertEqual(result['auth']['status'], 'UNVERIFIED')
        self.assertNotIn('login', result['probes'])

    def test_controller_preserves_selected_model_and_effort(self):
        from personal import core
        from personal.controller import controller
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            core.project_init(project, 'local contract test')
            from agenthub_test_support import owner_enable_codex
            owner_enable_codex(project)
            controller.task_create(project, [{'step_id':'STEP-01', 'role':'repair', 'agent':'codex',
                'model':'economy-model', 'reasoning_effort':'low',
                'expected_artifacts':['src/a.py']}], replace=True)
            request = core._request_for(project, core.load_state(project)['steps'][0])
            self.assertEqual(request['model'], 'economy-model')
            self.assertEqual(request['reasoning_effort'], 'low')

if __name__ == '__main__': unittest.main()
