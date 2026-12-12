"""Tests for authenticated Production Host dispatch and Windows Named Pipe transport."""
from __future__ import annotations

import ctypes
import os
import threading
from pathlib import Path
import struct
import tempfile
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
    _connect_pipe,
    _overlapped_io,
    build_pipe_sddl,
    decode_frame,
    encode_frame,
    validate_pipe_name,
)
from agenthub_host.keys import CngKeyProvider, KeyPurpose, TrustCatalogue, VerificationError
from agenthub_host.protocol import SecurityError
from agenthub_host.state import ReplayJournal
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
            "D:P(A;;0x0012019F;;;S-1-5-21-1-2-3)",
        )
        self.assertEqual(
            build_pipe_sddl("S-1-5-21-1-2-3", "S-1-5-21-1-2-4"),
            "D:P(A;;0x0012019F;;;S-1-5-21-1-2-3)(A;;GRGW;;;S-1-5-21-1-2-4)",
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
        self.state_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.state_dir.cleanup)
        self.journal = ReplayJournal(Path(self.state_dir.name) / "journal.sqlite3")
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
            journal=self.journal,
        )
        self.server = AuthenticatedDispatchServer(
            self.broker,
            deployment=self.deployment,
            host_key=self.host_key,
            authority_catalogue=self.auth_cat,
            expected_authority_sid=self.current["sid"],
            journal=self.journal,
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

    def test_every_lifecycle_action_requires_the_exact_service_instance(self):
        for action in ("prepare", "start", "poll", "cancel", "reconcile", "cleanup"):
            for service_instance, expected_code in (
                (None, "DISPATCH_SERVICE_INSTANCE_REQUIRED"),
                ("stale-service-instance", "DISPATCH_SERVICE_INSTANCE_MISMATCH"),
            ):
                payload = {
                    "schema": "agenthub.production-dispatch-request/1",
                    "request_id": "req-" + uuid.uuid4().hex,
                    "nonce": uuid.uuid4().hex,
                    "action": action,
                    "host_instance": self.deployment.host_instance,
                    "service_instance": service_instance,
                    "payload": {},
                    "issued_at": self.now,
                    "expires_at": self.now + 30,
                }
                envelope = self.auth_key.sign_envelope(
                    payload, operation="dispatch-request", issued_at=self.now,
                    expires_at=self.now + 30,
                )
                with self.subTest(action=action, service_instance=service_instance):
                    with self.assertRaises(SecurityError) as caught:
                        self.server.handle_request_envelope(
                            envelope, peer_sid=self.current["sid"], now=self.now
                        )
                    self.assertEqual(caught.exception.code, expected_code)

    def test_replay_nonce_persists_and_saturated_journal_does_not_evict(self):
        journal_path = Path(self.state_dir.name) / "one-slot.sqlite3"
        one_slot = ReplayJournal(journal_path, nonce_capacity=1)
        server = AuthenticatedDispatchServer(
            self.broker, deployment=self.deployment, host_key=self.host_key,
            authority_catalogue=self.auth_cat, journal=one_slot,
        )
        server._burn_nonce("one-live", self.now + 30, self.now, "svc")
        with self.assertRaises(SecurityError) as full:
            server._burn_nonce("must-not-evict", self.now + 30, self.now, "svc")
        self.assertEqual(full.exception.code, "DISPATCH_NONCE_CAPACITY")
        reopened = ReplayJournal(journal_path, nonce_capacity=1)
        server.journal = reopened
        with self.assertRaises(SecurityError) as replay:
            server._burn_nonce("one-live", self.now + 30, self.now + 1, "svc")
        self.assertEqual(replay.exception.code, "DISPATCH_NONCE_REPLAYED")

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

    def test_pipe_server_stop_cancels_blocked_connect_and_joins_thread(self):
        pipe_name = rf"\\.\pipe\AgentHub.ProductionHost.stop_{uuid.uuid4().hex[:16]}"
        pipe_server = WindowsNamedPipeServer(
            pipe_name, self.server, host_sid=self.current["sid"],
            authority_sid=self.current["sid"],
        )
        pipe_server.start()
        serving_thread = pipe_server._thread
        self.assertTrue(pipe_server.ready)
        pipe_server.stop(timeout=2.0)
        self.assertFalse(serving_thread.is_alive())
        self.assertFalse(pipe_server.ready)

    def test_incomplete_pipe_frame_is_bounded_and_service_stop_reclaims_thread(self):
        from agenthub_host.dispatch import _pipe_win32, _write_all_handle

        pipe_name = rf"\\.\pipe\AgentHub.ProductionHost.incomplete_{uuid.uuid4().hex[:16]}"
        pipe_server = WindowsNamedPipeServer(
            pipe_name, self.server, host_sid=self.current["sid"],
            authority_sid=self.current["sid"],
        )
        pipe_server.io_timeout = 0.25
        pipe_server.start()
        kernel32, _ = _pipe_win32()
        handle = kernel32.CreateFileW(
            pipe_name, 0xC0000000, 0, None, 3,
            0x00100000 | 0x00010000 | 0x40000000, None,
        )
        self.assertNotEqual(handle, 0)
        try:
            _write_all_handle(kernel32, handle, b"\x00\x00", timeout_seconds=1.0)
            time.sleep(0.5)
            self.assertTrue(pipe_server.ready)
        finally:
            kernel32.CloseHandle(handle)
        serving_thread = pipe_server._thread
        pipe_server.stop(timeout=2.0)
        self.assertFalse(serving_thread.is_alive())
        self.assertFalse(pipe_server.ready)


@unittest.skipUnless(os.name == "nt", "ctypes Win32 APIs required")
class OverlappedCancellationTests(unittest.TestCase):
    def _fake_kernel(self):
        test = self

        class FakeKernel:
            def __init__(self):
                self.closed = []
                self.completion_calls = 0

            def CreateEventW(self, *_args):
                return 101

            def WriteFile(self, *_args):
                return False

            def ConnectNamedPipe(self, *_args):
                return False

            def CancelIoEx(self, *_args):
                return True

            def GetOverlappedResult(self, _handle, _overlapped, _transferred, wait):
                test.assertTrue(wait)
                test.assertNotIn(101, self.closed)
                self.completion_calls += 1
                return False

            def WaitForSingleObject(self, *_args):
                test.fail("cancellation drain must use GetOverlappedResult(wait=True)")

            def CloseHandle(self, handle):
                self.closed.append(handle)
                return True

        return FakeKernel()

    def test_timeout_waits_for_cancel_completion_before_releasing_event(self):
        from unittest.mock import patch

        kernel = self._fake_kernel()
        buffer = ctypes.create_string_buffer(b"x")
        with patch("agenthub_host.dispatch.ctypes.get_last_error",
                   side_effect=[997, 996, 995]):
            with self.assertRaises(SecurityError) as caught:
                _overlapped_io(
                    kernel, 202, buffer, 1, write=True,
                    deadline=time.monotonic() - 1,
                )
        self.assertEqual(caught.exception.code, "DISPATCH_IO_TIMEOUT")
        self.assertEqual(kernel.completion_calls, 2)
        self.assertEqual(kernel.closed, [101])

    def test_stop_cancels_pending_pipe_io_and_drains_before_event_close(self):
        from unittest.mock import patch

        kernel = self._fake_kernel()
        buffer = ctypes.create_string_buffer(b"x")
        stop_event = threading.Event()
        stop_event.set()
        with patch("agenthub_host.dispatch.ctypes.get_last_error",
                   side_effect=[997, 995]):
            with self.assertRaises(SecurityError) as caught:
                _overlapped_io(
                    kernel, 202, buffer, 1, write=True,
                    deadline=time.monotonic() + 10, stop_event=stop_event,
                )
        self.assertEqual(caught.exception.code, "DISPATCH_IO_CANCELLED")
        self.assertEqual(kernel.completion_calls, 1)
        self.assertEqual(kernel.closed, [101])

    def test_connect_stop_drains_pending_connect_before_event_close(self):
        from unittest.mock import patch

        kernel = self._fake_kernel()
        stop_event = threading.Event()
        stop_event.set()
        with patch("agenthub_host.dispatch.ctypes.get_last_error",
                   side_effect=[997, 995]):
            self.assertFalse(_connect_pipe(kernel, 202, stop_event=stop_event))
        self.assertEqual(kernel.completion_calls, 1)
        self.assertEqual(kernel.closed, [101])

if __name__ == "__main__":
    unittest.main()
