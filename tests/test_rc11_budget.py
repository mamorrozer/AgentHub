import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import agenthub_data_root  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from personal import quota, core
from personal.workers import bridge
try:
    from agenthub_test_support import owner_enable_codex
except ModuleNotFoundError:
    from agenthub_test_support import owner_enable_codex

class BudgetRc11Tests(unittest.TestCase):
    @staticmethod
    def close_gateways():
        states = [entry['gateway'].state for entry in quota._GATEWAYS.values()]
        states += list(quota._RESERVATION_STATE.values())
        for state in states:
            state.close()
        quota._GATEWAYS.clear()
        quota._RESERVATION_STATE.clear()

    def test_external_worker_without_project_fails_closed(self):
        guard = bridge._begin_external_guard({'agent': 'codex'})
        self.assertIsNotNone(guard)
        self.assertEqual(guard['blocked']['status'], 'BLOCKED')

    @unittest.skipUnless(os.environ.get("AGENTHUB_CODEX_EXE"),
                         "codex CLI not configured; fail-closed RUNTIME_NOT_INSTALLED preserved")
    def test_uncertain_must_keep_reservation_after_restart(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory() as tmp:
            self.addCleanup(self.close_gateways)
            project = Path(tmp)
            owner_enable_codex(project)
            # RC1.2: Codex now has zero default budget.  An explicit owner
            # grant is required; the test must not depend on the old default.
            quota.grant(project, 'codex', 'execute', 1)
            decision = quota.acquire(entrypoint='controller', project=project,
                                     client='codex', model='codex-local', role='execute',
                                     step_id='uncertain', origin='controller')
            self.assertTrue(decision['allowed'])
            bridge._settle_external_guard({'decision': decision, 'project': project, 'client': 'codex'},
                                          {'status': 'UNCERTAIN'})
            self.close_gateways()
            bucket = next(b for b in quota.snapshot(project)['buckets'] if b['client'] == 'codex' and b['role'] == 'execute')
            self.close_gateways()
            self.assertEqual(bucket['reserved'], 1, bucket)
            self.assertEqual(bucket['spent'], 0, bucket)

    @unittest.skipUnless(os.environ.get("AGENTHUB_CODEX_EXE"),
                         "codex CLI not configured; fail-closed RUNTIME_NOT_INSTALLED preserved")
    def test_last_budget_is_reserved_once_across_processes_and_restart(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory() as tmp:
            self.addCleanup(self.close_gateways)
            project = Path(tmp)
            owner_enable_codex(project)
            quota.snapshot(project)
            quota.grant(project, 'codex', 'execute', 1)
            gate = project / 'go'
            child = '''import json,sys,time\nfrom pathlib import Path\nfrom personal import quota\np=Path(sys.argv[1]); marker=Path(sys.argv[2])\nwhile not marker.exists(): time.sleep(.01)\nd=quota.acquire(entrypoint="controller",project=p,client="codex",model="codex-local",role="execute",step_id=sys.argv[3],origin="controller")\nprint(json.dumps(d),flush=True)\n'''
            env = os.environ.copy()
            env['PYTHONPATH'] = str(ROOT)
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            children = [subprocess.Popen([sys.executable, '-c', child, str(project), str(gate), str(i)], cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(2)]
            gate.touch()
            results = []
            for proc in children:
                out, err = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, 0, err)
                results.append(json.loads(out))
            self.assertEqual(sum(bool(r['allowed']) for r in results), 1, results)
            self.close_gateways()
            bucket = next(b for b in quota.snapshot(project)['buckets'] if b['client'] == 'codex' and b['role'] == 'execute')
            self.close_gateways()
            self.assertEqual((bucket['reserved'], bucket['spent']), (1, 0), bucket)

    @unittest.skipUnless(os.environ.get("AGENTHUB_CODEX_EXE"),
                         "codex CLI not configured; fail-closed RUNTIME_NOT_INSTALLED preserved")
    def test_native_uncertain_keeps_reservation(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory() as tmp:
            self.addCleanup(self.close_gateways)
            project = Path(tmp)
            owner_enable_codex(project)
            quota.grant(project, 'codex', 'execute', 1)
            decision = quota.acquire(entrypoint='controller', project=project,
                                     client='codex', model='codex-local', role='execute',
                                     step_id='native-uncertain', origin='controller')
            self.assertTrue(decision['allowed'])
            core._settle_antigravity_guard({'decision': decision, 'project': project, 'client': 'codex'}, 'UNCERTAIN')
            self.close_gateways()
            bucket = next(b for b in quota.snapshot(project)['buckets'] if b['client'] == 'codex' and b['role'] == 'execute')
            self.close_gateways()
            self.assertEqual((bucket['reserved'], bucket['spent']), (1, 0), bucket)

if __name__ == '__main__':
    unittest.main()
