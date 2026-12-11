"""Fail-closed lifecycle integration; REAL CNG keys sign synthetic requests."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from tests.test_production_protocol import request


class ProductionBrokerTests(unittest.TestCase):
    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('agenthub_host.broker'),
                             'production broker has not been implemented')
        from agenthub_host.broker import ProductionHostBroker, Deployment
        return ProductionHostBroker, Deployment

    def test_no_deployment_is_blocked_and_port_stays_closed(self):
        Broker, _ = self.api()
        broker = Broker()
        self.assertEqual(broker.doctor()['status'],'BLOCKED')
        self.assertFalse(broker.supports_real_mode)
        from agenthub_workers.broker_port import HostLaunchBrokerPort, BrokerError
        port = HostLaunchBrokerPort(broker)
        self.assertFalse(port.test_only)
        with self.assertRaises(BrokerError) as caught:
            port.prepare(request())
        self.assertEqual(caught.exception.code,'REAL_SEND_DISABLED_PREVIEW')

    def test_claimed_ready_and_arbitrary_fields_cannot_admit(self):
        _, Deployment = self.api()
        with self.assertRaises((TypeError, ValueError)):
            Deployment.from_dict({'status':'READY','filesystem_verified':True,
                                  'network_verified':True,'supports_real_mode':True})

    def test_start_is_always_blocked_and_does_not_spawn(self):
        from unittest.mock import patch
        Broker, _ = self.api()
        broker = Broker()
        with patch('subprocess.Popen', side_effect=AssertionError('unexpected spawn')):
            from agenthub_host.protocol import SecurityError
            with self.assertRaises(SecurityError):
                broker.start({'state':'PREPARED','host_authorized':True,'pid':os.getpid()})

    def test_reconcile_cancel_cleanup_preserve_uncertainty_and_evidence(self):
        Broker, _ = self.api()
        from agenthub_host.state import ReplayJournal
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'journal.sqlite3'
            journal = ReplayJournal(path)
            journal.consume('grant','nonce','a'*64,'launch','old-service')
            broker = Broker(journal=journal)
            response = broker.reconcile({'launch_id':'launch'}, service_instance=broker.service_instance)
            self.assertEqual(response['state'],'UNKNOWN')
            self.assertFalse(response['retry_permitted'])
            self.assertEqual(broker.cancel({'launch_id':'launch'}, service_instance=broker.service_instance)['state'],'UNKNOWN')
            self.assertTrue(broker.cleanup({'launch_id':'launch'}, service_instance=broker.service_instance)['evidence_retained'])
            self.assertTrue(journal.audit()['valid'])
            self.assertEqual(journal.get('launch')['state'],'UNKNOWN')

    def test_unknown_handles_do_not_retarget_pid(self):
        Broker, _ = self.api()
        broker = Broker()
        for operation in (broker.poll,broker.cancel,broker.reconcile,broker.cleanup):
            self.assertEqual(operation({'pid':os.getpid()}, service_instance=broker.service_instance)['reason_code'],'LAUNCH_UNKNOWN')

    def test_doctor_cli_exits_blocked(self):
        self.api()
        run = subprocess.run([sys.executable,'-B','-m','agenthub_host','doctor'],
                             cwd=Path(__file__).resolve().parents[1],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode,2,run.stderr)
        self.assertEqual(json.loads(run.stdout)['status'],'BLOCKED')

    def test_doctor_does_not_provision_keys_or_open_state_database(self):
        from unittest.mock import patch
        Broker, _ = self.api()
        with (patch('agenthub_host.keys.CngKeyProvider.provision',side_effect=AssertionError('provision')) as provision,
              patch('agenthub_host.state.sqlite3.connect',side_effect=AssertionError('state write')) as connect):
            self.assertEqual(Broker().doctor()['status'],'BLOCKED')
            provision.assert_not_called()
            connect.assert_not_called()

    @unittest.skipUnless(os.name=='nt','native CNG required')
    def test_real_signed_grant_checks_precede_missing_deployment(self):
        Broker, Deployment = self.api()
        from agenthub_host.keys import CngKeyProvider, KeyPurpose, TrustCatalogue, VerificationError
        from agenthub_host.protocol import digest, MAX_GRANT_LIFETIME, SecurityError
        from agenthub_host.windows import measure_current_process
        current = measure_current_process()
        config = Deployment('synthetic-instance',current['sid'],'S-1-5-21-999-999-999-999',
                            'AgentHubSyntheticMissingService','synthetic-preprovisioned-profile')
        now = int(time.time())
        req = request()
        grant = dict(schema='agenthub.production-grant/1',grant_id='g',nonce='n',
                     host_instance=config.host_instance,host_sid=config.host_sid,
                     executor_sid=config.executor_sid,policy_sha256=config.policy_sha256,
                     request_sha256=req['request_sha256'],issued_at=now,expires_at=now+60)
        key = CngKeyProvider.provision('disposable-test-'+uuid.uuid4().hex,KeyPurpose.AUTHORITY)
        try:
            catalogue = TrustCatalogue([key.trust_record(not_before=now-10,not_after=now+120)])
            envelope = key.sign_envelope(grant,operation='launch-grant',issued_at=now,expires_at=now+60)
            broker = Broker(deployment=config,authority_catalogue=catalogue,
                            grant_provider=lambda _:envelope)
            oversized_envelope = key.sign_envelope(
                grant, operation='launch-grant', issued_at=now,
                expires_at=now+MAX_GRANT_LIFETIME+1,
            )
            broker.grant_provider = lambda _: oversized_envelope
            with self.assertRaises(VerificationError) as caught:
                broker.prepare(req, service_instance=broker.service_instance)
            self.assertIn('maximum lifetime', str(caught.exception))
            broker.grant_provider = lambda _: envelope
            with self.assertRaises(SecurityError) as caught:
                broker.prepare(req, service_instance=broker.service_instance)
            self.assertEqual(caught.exception.code,'PRODUCTION_DEPLOYMENT_BLOCKED')
            envelope['payload']['host_sid']='S-1-5-21-forged'
            with self.assertRaises(VerificationError):
                broker.prepare(req, service_instance=broker.service_instance)
            for field,value,code in [('host_sid','S-1-5-21-other','HOST_SID_MISMATCH'),
                     ('executor_sid',current['sid'],'EXECUTOR_SID_MISMATCH'),
                     ('host_instance','other','HOST_INSTANCE_MISMATCH'),
                     ('expires_at',now,'GRANT_EXPIRED_OR_INVALID_TIME')]:
                signed = key.sign_envelope({**grant,field:value},operation='launch-grant',
                                          issued_at=now,expires_at=now+60)
                broker.grant_provider=lambda _,signed=signed:signed
                with self.assertRaises(SecurityError) as caught:
                    broker.prepare(req, service_instance=broker.service_instance)
                self.assertEqual(caught.exception.code,code)
        finally:
            key.delete_disposable_for_test()


if __name__=='__main__':
    unittest.main()
