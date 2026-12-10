"""Tests for authenticated Production Host dispatch and Windows Named Pipe transport."""
from __future__ import annotations

import os
import struct
import time
import unittest
import uuid

from agenthub_host.broker import Deployment, ProductionHostBroker
from agenthub_host.dispatch import (
    AuthenticatedDispatchClient,
    AuthenticatedDispatchServer,
    MAX_FRAME_BYTES,
    WindowsNamedPipeClient,
    WindowsNamedPipeServer,
    build_pipe_sddl,
    decode_frame,
    encode_frame,
    validate_pipe_name,
)
from agenthub_host.keys import CngKeyProvider, KeyPurpose, TrustCatalogue, VerificationError
from agenthub_host.protocol import SecurityError
from agenthub_host.windows import measure_current_process


class DispatchFramingTests(unittest.TestCase):
    def test_frame_roundtrip_and_bounds(self):
        raw = encode_frame({"hello": "world", "n": 1})
        self.assertEqual(decode_frame(raw), {"hello": "world", "n": 1})
        with self.assertRaises(SecurityError):
            decode_frame(b"\x00\x01")
        with self.assertRaises(SecurityError):
            decode_frame(struct.pack(">I", 0))
        with self.assertRaises(SecurityError):
            decode_frame(struct.pack(">I", MAX_FRAME_BYTES + 1) + b"{}")
        with self.assertRaises(SecurityError):
            decode_frame(struct.pack(">I", 4) + b"{}")
        with self.assertRaises(SecurityError):
            decode_frame(struct.pack(">I", 3) + b"bad")
        with self.assertRaises(SecurityError):
            encode_frame({"blob": "a" * (MAX_FRAME_BYTES + 10)})

    def test_pipe_name_and_sddl_validation(self):
        valid = r"\\.\pipe\AgentHub.ProductionHost.test-01"
        self.assertEqual(validate_pipe_name(valid), valid)
        with self.assertRaises(ValueError):
            validate_pipe_name(r"\\.\pipe\OtherPipe")
        self.assertEqual(
            build_pipe_sddl("S-1-5-21-1-2-3", "S-1-5-21-1-2-3"),
            "D:P(A;;GA;;;S-1-5-21-1-2-3)",
        )
        self.assertEqual(
            build_pipe_sddl("S-1-5-21-1-2-3", "S-1-5-21-1-2-4"),
            "D:P(A;;GA;;;S-1-5-21-1-2-3)(A;;GA;;;S-1-5-21-1-2-4)",
        )


@unittest.skipUnless(os.name == "nt", "native CNG and Windows Named Pipes required")
class AuthenticatedDispatchTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.current = measure_current_process()
        self.auth_key = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex, KeyPurpose.AUTHORITY)
        self.host_key = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex, KeyPurpose.HOST)
        self.addCleanup(self.auth_key.delete_disposable_for_test)
        self.addCleanup(self.host_key.delete_disposable_for_test)
        self.auth_cat = TrustCatalogue([self.auth_key.trust_record(not_before=self.now - 60, not_after=self.now + 3600)])
        self.host_cat = TrustCatalogue([self.host_key.trust_record(not_before=self.now - 60, not_after=self.now + 3600)])
        self.deployment = Deployment(
            host_instance="dispatch-test-host",
            host_sid=self.current["sid"],
            executor_sid="S-1-5-21-999-888-777-1001",
            service_name="AgentHubSyntheticMissingService",
            profile_name="synthetic-profile",
        )
        self.broker = ProductionHostBroker(
            deployment=self.deployment,
            host_key=self.host_key,
            authority_catalogue=self.auth_cat,
            host_catalogue=self.host_cat,
        )
        self.server = AuthenticatedDispatchServer(
            self.broker,
            deployment=self.deployment,
            host_key=self.host_key,
            authority_catalogue=self.auth_cat,
            expected_authority_sid=self.current["sid"],
        )

    def test_cng_mutual_auth_doctor_and_replay_rejection(self):
        captured = []

        def transport(frame):
            captured.append(frame)
            return self.server.handle_frame(frame, peer_sid=self.current["sid"], now=self.now)

        client = AuthenticatedDispatchClient(
            transport,
            deployment=self.deployment,
            authority_key=self.auth_key,
            host_catalogue=self.host_cat,
        )
        doctor_res = client.call("doctor", {"challenge_nonce": "a" * 32}, now=self.now)
        self.assertEqual(doctor_res["status"], "BLOCKED")
        self.assertEqual(doctor_res["schema"], "agenthub.production-host-doctor/1")

        # Replaying the exact same signed frame must fail closed.
        with self.assertRaises(SecurityError) as caught:
            self.server.handle_frame(captured[0], peer_sid=self.current["sid"], now=self.now)
        self.assertEqual(caught.exception.code, "DISPATCH_NONCE_REPLAYED")

    def test_peer_sid_mismatch_tamper_wrong_purpose_and_expiry_rejected(self):
        req_payload = {
            "schema": "agenthub.production-dispatch-request/1",
            "request_id": "req-1",
            "nonce": "nonce-1",
            "action": "doctor",
            "host_instance": self.deployment.host_instance,
            "service_instance": None,
            "payload": {},
            "issued_at": self.now,
            "expires_at": self.now + 30,
        }
        env = self.auth_key.sign_envelope(
            req_payload, operation="dispatch-request", issued_at=self.now, expires_at=self.now + 30
        )
        with self.assertRaises(SecurityError) as sid_err:
            self.server.handle_request_envelope(env, peer_sid="S-1-5-21-1-1-1-999", now=self.now)
        self.assertEqual(sid_err.exception.code, "DISPATCH_PEER_SID_MISMATCH")

        tampered = {**env, "payload": {**env["payload"], "action": "cleanup"}}
        with self.assertRaises(VerificationError):
            self.server.handle_request_envelope(tampered, peer_sid=self.current["sid"], now=self.now)

        with self.assertRaises(VerificationError):
            self.server.handle_request_envelope(env, peer_sid=self.current["sid"], now=self.now + 120)

        wrong_purpose = self.host_key.sign_envelope(
            req_payload, operation="dispatch-request", issued_at=self.now, expires_at=self.now + 30
        )
        with self.assertRaises(VerificationError):
            self.server.handle_request_envelope(wrong_purpose, peer_sid=self.current["sid"], now=self.now)

    def test_windows_named_pipe_roundtrip_with_real_sddl_and_cng(self):
        pipe_name = rf"\\.\pipe\AgentHub.ProductionHost.test_{uuid.uuid4().hex[:16]}"
        pipe_server = WindowsNamedPipeServer(
            pipe_name,
            self.server,
            host_sid=self.current["sid"],
            authority_sid=self.current["sid"],
        )
        pipe_server.start()
        try:
            pipe_client = WindowsNamedPipeClient(pipe_name)
            client = AuthenticatedDispatchClient(
                pipe_client.send,
                deployment=self.deployment,
                authority_key=self.auth_key,
                host_catalogue=self.host_cat,
            )
            res = client.call("doctor", {"challenge_nonce": "n" * 32})
            self.assertEqual(res["schema"], "agenthub.production-host-doctor/1")
            self.assertEqual(res["status"], "BLOCKED")
        finally:
            pipe_server.stop()


if __name__ == "__main__":
    unittest.main()
