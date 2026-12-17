"""Hard-exit tests. No provider, no repository or global scheduler writes."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native as native
from agenthub_orchestration.lean import run

CHILD = """
import os,sys,tempfile
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from agenthub_orchestration import lean,lean_native,lean_schedule
folder=Path(sys.argv[2])
tempfile.tempdir=str(folder.parent)
stage=sys.argv[3]
def fake(work,model,prompt,timeout):
    assert not (work/'secret').exists()
    if 'review' == stage and (work/'mod').read_text()=='new':
        return 'PASS',{}
    (work/'mod').write_text('bad' if stage=='repair' and not (folder/'return-0.json').exists() else 'new')
    return 'done',{}
lean_native.launch=fake
finish=lean_schedule.Schedule.finish
def stop(self,*args):
    if stage=='after':
        finish(self,*args)
    if stage not in ('review','repair') or (folder/'return-1.json').exists():
        os._exit(27)
    return finish(self,*args)
lean_schedule.Schedule.finish=stop
job=dict(goal='fixture', harness='native', leader_plan=dict(strategy='api',risks='edge',acceptance='test'),
         inputs={'mod':'old','secret':'do not share'},private_inputs=['secret'], tasks={'mod':'fix'},
         check=[sys.executable,'-c',"assert open('mod').read()=='new'"])
lean.run(folder,job,limit=3 if stage=="repair" else 2)
"""


class ReturnTests(unittest.TestCase):
    def crash(self, stage):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))/'run-exit'
        folder.mkdir()
        proc = subprocess.run([sys.executable,'-I','-B','-c',CHILD,
                               str(Path(native.__file__).resolve().parents[1]),str(folder),stage],timeout=20)
        self.assertEqual(proc.returncode,27)
        self.assertNotIn('do not share',(folder/'return-0.json').read_text())
        return folder

    def test_reconcile(self):
        for stage in ('before','after','review'):
            with self.subTest(stage=stage):
                folder = self.crash(stage)
                with patch.object(native,'launch',return_value=('PASS',{})) as worker:
                    row = run(folder)
                    self.assertEqual(row['status'],'CHECK_EXIT_ZERO',row)
                    self.assertEqual(run(folder),row)
                    self.assertEqual(worker.call_count,int(stage!='review'))
                self.assertEqual((row['attempts'],row['remaining']),(2,0))
                self.assertEqual((folder/'candidate/mod').read_text(),'new')
                with closing(sqlite3.connect(folder.parent/'cooldown.sqlite')) as db, db:
                    self.assertEqual(db.execute("SELECT count(*) FROM lean_attempt WHERE status='ok'").fetchone(),(2,))
                    self.assertEqual(db.execute("SELECT count(*) FROM lean_native_lease").fetchone(),(0,))

    def test_drift(self):
        for file in ('request','return-0','attempts','lease','budget'):
            with self.subTest(file=file):
                folder = self.crash('before')
                path = folder/(file+'.json')
                if file=='lease':
                    with closing(sqlite3.connect(folder.parent/'cooldown.sqlite')) as db, db:
                        db.execute("UPDATE lean_native_lease SET lane='different'")
                elif file=='attempts':
                    path.unlink()
                else:
                    row=json.loads(path.read_bytes())
                    if file=='request':
                        row['job']['goal']='changed'
                    elif file=='budget':
                        row.update(records={},consumed=0)
                    else:
                        row['body']['outputs']['mod']='forged'
                    path.write_text(json.dumps(row))
                with patch.object(native,'launch') as worker:
                    self.assertEqual(run(folder)['status'],'BLOCKED')
                    worker.assert_not_called()
                self.assertFalse((folder/'candidate').exists())

    def test_changed_log_never_reuses_review(self):
        folder = self.crash('review')
        (folder/'check-0.txt').write_text('forged')
        with patch.object(native,'launch') as worker:
            result = run(folder)
            self.assertEqual(result['status'],'BLOCKED')
            self.assertIn('binding changed',result['reason'])
            worker.assert_not_called()

    def test_meter_keeps_interrupted_evidence(self):
        from agenthub_orchestration.lean_meter import measure, _persist
        from agenthub_orchestration.lean_cli import MARKS
        folder = self.crash('before')
        path = folder/'meter.json'
        event, = json.loads((folder/'attempts.json').read_bytes())
        progress = folder/'progress-0.json'
        marks = dict.fromkeys(MARKS)
        marks['created'] = 7
        progress.write_text(json.dumps(dict(ticket='other',cli_ms=marks)))
        self.assertNotIn('cli_ms', measure(folder)['workers'][0])
        progress.write_text(json.dumps(dict(ticket=event['ticket'],cli_ms=marks)))
        report = measure(folder)
        self.assertEqual(report['handoff']['action'],'VALIDATE_RETURN')
        self.assertEqual(report['workers'][0]['cli_ms'],marks)
        self.assertIsNone(report['total_cost'])
        _persist(path,report)
        _persist(path,report)
        self.assertFalse(list(folder.glob('prior-meter-*')))
        (folder/'return-0.json').unlink()
        updated = measure(folder)
        self.assertEqual(updated['handoff']['action'],'UNKNOWN_HOLD')
        _persist(path,updated)
        archive, = folder.glob('prior-meter-*.json')
        self.assertEqual(json.loads(archive.read_bytes()),report)

    def test_repair_reply_reused_with_reserved_reviewer(self):
        folder = self.crash('repair')
        with patch.object(native,'launch',return_value=('PASS',{})) as worker:
            row = run(folder)
            self.assertEqual(row['status'],'CHECK_EXIT_ZERO',row)
            self.assertEqual((row['attempts'],row['repairs'],row['remaining']),(3,1,0))
            worker.assert_called_once()
        self.assertEqual(json.loads((folder/'return-0.json').read_bytes())['body']['outputs']['mod'],'bad')
        self.assertEqual((folder/'candidate/mod').read_text(),'new')

    def test_repeated_hold_preserves_prior_reason(self):
        folder = self.crash('before')
        (folder/'return-0.json').unlink()
        with patch.object(native,'launch') as worker:
            first = run(folder)
            self.assertEqual(first['status'],'BLOCKED')
            self.assertEqual(run(folder)['remaining'],1)
            worker.assert_not_called()
        prior, = folder.glob('prior-summary-*.json')
        self.assertEqual(json.loads(prior.read_bytes()),first)
