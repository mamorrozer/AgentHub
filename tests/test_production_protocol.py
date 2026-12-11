"""SYNTHETIC request and durable state tests; no isolation claims."""
import copy
from contextlib import closing
import concurrent.futures
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from agenthub_workers.broker_port import build_launch_request


def request():
    return build_launch_request(
        dict(client_id='synthetic', task_id='t', plan_id='p', step_id='s',
             run_id='r', attempt_id='a'), adapter_id='synthetic',
        argv=['C:\\synthetic\\worker.exe', '--synthetic'], cwd='C:\\synthetic',
        env={}, timeout_seconds=30, prompt_sha256='a'*64,
        input_manifest_sha256='b'*64, budget={'max_tokens': 100}, real_mode=True)


class ProductionProtocolTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('agenthub_host.protocol'),
                             'production protocol has not been implemented')
        from agenthub_host import protocol
        self.p = protocol
        self.req = request()
        self.binding = dict(host_instance='h', host_sid='S-1-5-21-1',
                            executor_sid='S-1-5-21-2', policy_sha256='c'*64)
        self.grant = dict(schema='agenthub.production-grant/1', grant_id='g',
                          nonce='n', request_sha256=self.req['request_sha256'],
                          issued_at=100, expires_at=160, **self.binding)

    def test_valid_request_and_grant(self):
        self.assertEqual(self.p.validate_request(self.req), self.req['request_sha256'])
        self.p.validate_grant_payload(self.grant, self.req, now=110, **self.binding)

    def test_request_mutations_and_unbound_extra_fields_rejected(self):
        for field, value in [('argv', ['other']), ('cwd', 'other'), ('env', {'X':'x'}),
                             ('budget', {}), ('test_only', True), ('real_mode', False),
                             ('timeout_seconds', True), ('timeout_seconds', float('nan')),
                             ('injected_grant', {'ignored': True})]:
            with self.subTest(field=field, value=value):
                req = {**self.req, field:value}
                with self.assertRaises(self.p.SecurityError):
                    self.p.validate_request(req)

    def test_rehashed_invalid_requests_rejected(self):
        for field, value in [('test_only',True), ('real_mode',False),
                             ('require_host_fact',False), ('argv',[]),
                             ('env',{'API_KEY':'must-not-be-journaled'}),
                             ('timeout_seconds',0), ('timeout_seconds',3601),
                             ('timeout_seconds',10**400),
                             ('prompt_sha256','x'), ('argv',['relative.exe']),
                             ('cwd','relative'), ('env',{'Path':'x'})]:
            with self.subTest(field=field):
                req = {**self.req, field:value}
                req['request_sha256'] = self.p.digest({k:v for k,v in req.items()
                                                       if k!='request_sha256'})
                with self.assertRaises(self.p.SecurityError):
                    self.p.validate_request(req)

    def test_binding_time_and_schema_rejected(self):
        for field, value in [('host_instance','another'), ('host_sid','S-1-5-21-9'),
                             ('executor_sid',self.binding['host_sid']),
                             ('policy_sha256','d'*64), ('request_sha256','f'*64),
                             ('schema','ah-test-only-key/1'), ('issued_at',111),
                             ('issued_at',True), ('expires_at',110),
                             ('expires_at',500), ('nonce',''), ('extra',True)]:
            with self.subTest(field=field):
                with self.assertRaises(self.p.SecurityError):
                    self.p.validate_grant_payload({**self.grant, field:value},
                                                 self.req, now=110, **self.binding)

    def test_signed_grant_is_bounded_by_signing_envelope(self):
        # A verifier must compare payload lifetime to authenticated envelope.
        from unittest.mock import patch
        envelope = dict(payload=self.grant, issued_at=100, expires_at=120)
        with patch('agenthub_host.keys.verify_envelope', return_value=self.grant):
            with self.assertRaises(self.p.SecurityError):
                self.p.verify_grant(envelope, object(), self.req, now=110, **self.binding)


class ProductionStateTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('agenthub_host.state'),
                             'durable replay journal has not been implemented')
        from agenthub_host.state import ReplayJournal, StateError
        self.Journal, self.Error = ReplayJournal, StateError
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'host.sqlite3'
        self.j = self.Journal(self.path)

    def test_duplicate_grant_and_nonce_burned_across_reopen(self):
        self.j.consume('grant', 'nonce', 'a'*64, 'launch', 'service-one')
        reopened = self.Journal(self.path)
        for grant,nonce in [('grant','new'), ('new','nonce')]:
            with self.assertRaises(self.Error):
                reopened.consume(grant,nonce,'a'*64,'other','service-two')
        self.assertEqual(reopened.get('launch')['state'],'CONSUMED')

    def test_concurrent_replay_has_exactly_one_winner(self):
        def compete(i):
            try:
                self.Journal(self.path).consume('g','n','a'*64,str(i),'h')
                return True
            except self.Error:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(compete, range(8)))
        self.assertEqual(sum(results),1)
        self.assertTrue(self.j.audit()['valid'])

    def test_recovery_never_reexecutes_or_releases_grant(self):
        self.j.consume('g','n','a'*64,'l','old-service')
        self.assertEqual(self.j.recover('new-service'), ['l'])
        self.assertEqual(self.j.get('l')['state'],'UNKNOWN')
        with self.assertRaises(self.Error):
            self.j.consume('g','n','a'*64,'l2','new-service')
        self.assertEqual(self.j.recover('new-service'),[])

    def test_journal_hash_chain_detects_event_tampering(self):
        import sqlite3
        self.j.consume('g','n','a'*64,'l','h')
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("UPDATE events SET payload='{}' WHERE seq=1")
        self.assertFalse(self.j.audit()['valid'])
        with self.assertRaises(self.Error):
            self.j.consume('g2','n2','a'*64,'l2','h')

    def test_state_table_tampering_also_detected(self):
        import sqlite3
        self.j.consume('g','n','a'*64,'l','h')
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("UPDATE launches SET state='SUCCEEDED' WHERE launch_id='l'")
        self.assertFalse(self.j.audit()['valid'])

    def test_illegal_transition_cannot_reopen_consumed_authority(self):
        self.j.consume('g','n','a'*64,'l','h')
        with self.assertRaises(self.Error):
            self.j.transition('l','READY',expected_state='CONSUMED')
        self.j.transition('l','UNKNOWN',expected_state='CONSUMED')
        with self.assertRaises(self.Error):
            self.j.transition('l','RUNNING',expected_state='UNKNOWN')

    def test_no_request_or_secret_contents_persisted(self):
        self.j.consume('g','n','a'*64,'l','h')
        self.assertNotIn(b'must-not-be-journaled', self.path.read_bytes())
        self.assertEqual(set(self.j.get('l')), {'launch_id','grant_id','nonce',
                         'request_sha256','service_instance','state','fact_sha256'})

    def test_read_uses_single_snapshot_during_concurrent_transition(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        self.j.consume('g','n','a'*64,'l','h')
        writer = self.Journal(self.path)
        original_db = self.j._db
        fired = False

        class Proxy:
            def __init__(self, db):
                self.db = db

            def execute(self, sql, *args):
                nonlocal fired
                if sql == 'SELECT * FROM launches' and not fired:
                    fired = True
                    writer.transition('l','UNKNOWN',expected_state='CONSUMED')
                return self.db.execute(sql,*args)

        @contextmanager
        def interleaved_db():
            with original_db() as db:
                yield Proxy(db)

        with patch.object(self.j,'_db',interleaved_db):
            self.assertEqual(self.j.get('l')['state'],'CONSUMED')
        self.assertTrue(fired)
        self.assertEqual(writer.get('l')['state'],'UNKNOWN')

    def test_process_crash_after_durable_consume_preserves_replay(self):
        import subprocess
        import sys
        code = ("import os,sys; from agenthub_host.state import ReplayJournal; "
                "ReplayJournal(sys.argv[1]).consume('crash-g','crash-n','a'*64,'crash-l','dead'); "
                "os._exit(19)")
        child = subprocess.run([sys.executable,'-B','-c',code,str(self.path)],
                               capture_output=True,timeout=20)
        self.assertEqual(child.returncode,19,child.stderr)
        self.assertEqual(self.j.recover('restarted'),['crash-l'])
        self.assertEqual(self.j.get('crash-l')['state'],'UNKNOWN')
        with self.assertRaises(self.Error):
            self.j.consume('crash-g','crash-n','a'*64,'new','restarted')


if __name__ == '__main__':
    unittest.main()
