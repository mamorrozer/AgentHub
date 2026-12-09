import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from personal.workers import bridge, codex_bridge
from personal.controller.execution import map_worker_result
from agenthub_codex.runner import NativeSessionRunner
from agenthub_codex import argv

class ProviderClosureTests(unittest.TestCase):
    def test_quota_receives_decision_and_settles_launch_failure(self):
        decision = {'reservation_id': 4}
        guard = {'decision': decision, 'project': Path('.'), 'client': 'codex'}
        with patch.object(bridge, '_begin_external_guard', return_value=guard), patch('personal.quota.begin_launch', return_value={'ok': False, 'code': 'FAIL'}) as begin, patch.object(bridge, '_settle_external_guard') as settle:
            result = bridge._execute_codex({})
        begin.assert_called_once_with(decision)
        settle.assert_called_once_with(guard, result)
    def test_launch_fact_survives_normalization(self):
        mapped = map_worker_result({'status': 'FAILED', 'launch_started': True, 'session_id': 's', 'model_id': 'm'})
        self.assertTrue(mapped.get('launch_started'))
        self.assertEqual(mapped.get('session_id'), 's')
        self.assertEqual(mapped.get('model_id'), 'm')
    def test_native_child_environment_drops_secrets_and_keeps_recursion(self):
        with tempfile.TemporaryDirectory() as temp:
            runner = NativeSessionRunner({}, temp, env={'PATH':'synthetic', 'OPENAI_API_KEY':'fixture', 'UNRELATED':'fixture'})
            env = runner._env_for_child()
            self.assertNotIn('OPENAI_API_KEY', env)
            self.assertNotIn('UNRELATED', env)
            self.assertEqual(env['AGENTHUB_WORKER_DEPTH'], '1')
    def test_prompt_operand_separator_and_controls(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg = {'executable': __import__('sys').executable, 'model':'synthetic', 'reasoning_effort':'low'}
            spec = argv.build_exec_argv(cfg, '--prompt', temp)
            self.assertEqual(spec.argv[-2:], ['--', '--prompt'])
            for prompt in ['bad\x00value', 'x'*4097]:
                with self.assertRaises(Exception):
                    argv.build_exec_argv(cfg, prompt, temp)
    def test_codex_adapter_records_requested_model_without_nameerror(self):
        class Adapter:
            adapter_id = 'synthetic'
            def prepare(self, task): return {'status':'PREPARED'}
            def start(self, task): return {'status':'RESULT_READY'}
            def collect_artifacts(self, task): return {'status':'RESULT_READY','data':{}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = codex_bridge._drive_adapter(Adapter(), {}, project=root, run_id='synthetic', step_id='s', attempt=1, run_root=root, host_instance_id='h', broker_root=root, broker_state=root, timeout_seconds=1)
        self.assertEqual(result['status'], 'RESULT_READY', result)

    def test_unpinned_discovery_is_blocked_before_probe(self):
        from personal import routing
        with patch.object(routing, '_agy_path', return_value=__import__('sys').executable), patch('personal.clients.registry._configured_agy_pin', return_value=''), patch.object(routing.subprocess, 'run') as launch:
            self.assertEqual(routing.available_models(True)['status'], 'AGY_CLI_SHA_MISMATCH')
            launch.assert_not_called()

    def test_missing_pin_does_not_report_cli_ready(self):
        from personal.clients import registry
        from unittest.mock import Mock
        module = Mock()
        module.discover_antigravity.return_value = {'interfaces': {'agy_cli': {'executable':'synthetic', 'executable_sha256':'a'*64}}}
        with patch.object(registry, '_agy_module', return_value=module), patch.object(registry, '_configured_agy_pin', return_value=''):
            result = registry._antigravity_state()
            self.assertEqual(result['status'], 'AGY_CLI_SHA_MISMATCH')

    def test_local_task_does_not_consult_online_catalog(self):
        from personal import routing
        with patch('agenthub_model_router.integration.apply_routing_decision', side_effect=AssertionError('online router consulted')):
            result = routing.recommend({'agent':'local','role':'verify'}, project='synthetic')
            self.assertEqual(result['agent'], 'local')
            self.assertFalse(result.get('routing_blocked'))

    def test_stderr_is_drained_without_blocking_protocol(self):
        import os, sys
        from agenthub_codex.appserver import StdioTransport
        with tempfile.TemporaryDirectory() as temp:
            transport = StdioTransport([sys.executable, '-u', '-c', "import sys; sys.stderr.write('x'*200000); sys.stderr.flush(); print('ready',flush=True); sys.stdin.readline()"], dict(os.environ), temp)
            try:
                self.assertEqual(transport.read(5).strip(), 'ready')
                self.assertLessEqual(len(transport.stderr_tail(10000)), 8192)
            finally:
                transport.stop()

    def test_preview_gate_blocks_real_broker_before_prepare(self):
        from agenthub_workers.broker_port import HostLaunchBrokerPort, BrokerError
        from unittest.mock import Mock
        broker = Mock(is_host_broker=True, test_only=False)
        with self.assertRaises(BrokerError) as error:
            HostLaunchBrokerPort(broker).prepare({'real_mode':True, 'test_only':False})
        self.assertEqual(error.exception.code, 'REAL_SEND_DISABLED_PREVIEW')
        broker.prepare.assert_not_called()

    def test_two_projects_same_reservation_id_settle_their_own_databases(self):
        from personal import quota
        from tools.engineering_ops.budget_policy import Gateway
        from tools.engineering_ops.quota_state import QuotaState
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = QuotaState(root / 'first.sqlite3')
            second = QuotaState(root / 'second.sqlite3')
            try:
                config = {'project_allowlist':['first','second'], 'offline':False,
                          'model_catalog': {'codex':['gpt-6.1-sol']},
                          'budgets': {'codex': {'execute':2}}}
                gateways = {'first': Gateway(config, state=first), 'second': Gateway(config, state=second)}
                with patch.object(quota, 'gateway', side_effect=lambda project: gateways[Path(project).name]), patch('personal.authorization.decide', return_value={'allowed': True}):
                    decisions = [quota.acquire(entrypoint='worker', project=root / name, client='codex', model='gpt-6.1-sol', origin='worker', step_id=name) for name in ('first', 'second')]
                self.assertTrue(all(d['allowed'] for d in decisions), decisions)
                self.assertEqual(decisions[0]['reservation_id'], decisions[1]['reservation_id'])
                self.assertTrue(quota.begin_launch(decisions[0])['ok'])
                self.assertTrue(quota.confirm_started(decisions[0])['ok'])
                quota.complete(decisions[0], usage={'input_tokens':3}, observed_model='synthetic')
                quota.abort(decisions[1], 'SYNTHETIC_NOT_STARTED')
                self.assertEqual(first.budget('codex','execute'), {'limit':2, 'spent':1, 'reserved':0})
                self.assertEqual(second.budget('codex','execute'), {'limit':2, 'spent':0, 'reserved':0})
            finally:
                first.close()
                second.close()
                for key, value in list(quota._RESERVATION_STATE.items()):
                    if value is first or value is second:
                        quota._RESERVATION_STATE.pop(key, None)

if __name__ == '__main__': unittest.main()
