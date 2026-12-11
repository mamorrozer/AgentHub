"""REAL Windows primitive tests; not independent production enrollment evidence."""
import copy
import base64
import ctypes
import hashlib
import importlib.util
import sys
import unittest
import uuid
from unittest.mock import patch


class MissingImplementation(unittest.TestCase):
    def test_production_key_provider_exists(self):
        try:
            spec = importlib.util.find_spec("agenthub_host.keys")
        except ModuleNotFoundError:
            spec = None
        self.assertIsNotNone(spec, "production Windows CNG key provider is missing")


if importlib.util.find_spec("agenthub_host") is not None:
    from agenthub_host.keys import (CngKeyProvider, KeyProviderError, KeyPurpose,
                                    TrustCatalogue, VerificationError, verify_envelope)

    @unittest.skipUnless(sys.platform == "win32", "REAL CNG primitive requires Windows")
    class RealWindowsCngTests(unittest.TestCase):
        def setUp(self):
            self.name = "disposable-test-" + uuid.uuid4().hex
            self.key = CngKeyProvider.provision(self.name, KeyPurpose.AUTHORITY)
            self.addCleanup(self.dispose)
            self.record = self.key.trust_record(not_before=100, not_after=500)
            self.catalogue = TrustCatalogue([self.record])
            self.envelope = self.key.sign_envelope(
                {"principal": "disposable", "epoch": 3}, operation="enroll-host",
                issued_at=200, expires_at=400)

        def dispose(self):
            if self.key is not None:
                self.key.delete_disposable_for_test()
                self.key = None

        def verify(self, envelope=None, catalogue=None, **kwargs):
            return verify_envelope(envelope or self.envelope,
                                   catalogue or self.catalogue,
                                   expected_purpose=kwargs.get("purpose", KeyPurpose.AUTHORITY),
                                   expected_operation=kwargs.get("operation", "enroll-host"),
                                   now=kwargs.get("now", 250),
                                   max_lifetime=kwargs.get("max_lifetime"))

        def test_real_sign_public_verify_reopen_and_private_export_refused(self):
            self.assertEqual(self.verify()["epoch"], 3)
            identity = self.key.public_identity()
            self.assertEqual(identity["key_id"], "cng-p256-sha256:" + identity["fingerprint"])
            self.assertTrue(self.key.private_export_is_forbidden())
            self.key.close()
            self.key = CngKeyProvider.open(self.name, KeyPurpose.AUTHORITY)
            self.assertEqual(self.key.public_identity(), identity)
            self.assertEqual(self.verify()["epoch"], 3)

        def test_missing_key_is_not_recreated_and_wrong_role_cannot_open(self):
            with self.assertRaises(KeyProviderError):
                CngKeyProvider.open(self.name, KeyPurpose.HOST)
            self.dispose()
            for _ in range(2):
                with self.assertRaises(KeyProviderError):
                    CngKeyProvider.open(self.name, KeyPurpose.AUTHORITY)

        def test_provision_does_not_overwrite_existing(self):
            identity = self.key.public_identity()
            with self.assertRaises(KeyProviderError):
                CngKeyProvider.provision(self.name, KeyPurpose.AUTHORITY)
            self.assertEqual(self.key.public_identity(), identity)

        def test_signature_payload_purpose_operation_and_mode_tampering_rejected(self):
            for field, value in [("signature", "A" * 88), ("payload", {"epoch": 4}),
                                 ("purpose", "host"), ("operation", "launch-worker"),
                                 ("mode", "TEST_ONLY"), ("schema", "agenthub.test/1"),
                                 ("key_id", "other"), ("fingerprint", "0" * 64)]:
                with self.subTest(field=field):
                    altered = copy.deepcopy(self.envelope)
                    altered[field] = value
                    with self.assertRaises(VerificationError):
                        self.verify(altered)
            with self.assertRaises(VerificationError):
                self.verify(purpose=KeyPurpose.HOST)
            with self.assertRaises(VerificationError):
                self.verify(operation="launch-worker")

        def test_expiry_not_yet_valid_and_revocation_rejected(self):
            for now in (199, 400, 500):
                with self.subTest(now=now), self.assertRaises(VerificationError):
                    self.verify(now=now)
            for update in ({"revoked": True}, {"not_after": 240}, {"not_before": 260}):
                record = dict(self.record, **update)
                with self.subTest(update=update), self.assertRaises(VerificationError):
                    self.verify(catalogue=TrustCatalogue([record]))

        def test_pinned_catalogue_validates_fingerprint_and_key_identity(self):
            for field in ("fingerprint", "key_id", "public_key"):
                record = dict(self.record, **{field: "bad"})
                with self.subTest(field=field), self.assertRaises(VerificationError):
                    TrustCatalogue([record])
            with self.assertRaises(VerificationError):
                TrustCatalogue([self.record, self.record])

        def test_catalogue_fingerprint_pin_checks_role_validity_revocation_and_lifetime(self):
            fingerprint = self.record["fingerprint"]
            self.assertTrue(self.catalogue.pins_fingerprint(
                fingerprint, purpose=KeyPurpose.AUTHORITY, now=250
            ))
            self.assertFalse(self.catalogue.pins_fingerprint(
                fingerprint, purpose=KeyPurpose.HOST, now=250
            ))
            revoked = TrustCatalogue([dict(self.record, revoked=True)])
            self.assertFalse(revoked.pins_fingerprint(
                fingerprint, purpose=KeyPurpose.AUTHORITY, now=250
            ))
            self.assertFalse(self.catalogue.pins_fingerprint(
                fingerprint, purpose=KeyPurpose.AUTHORITY, now=500
            ))
            with self.assertRaisesRegex(VerificationError, "maximum lifetime"):
                self.verify(max_lifetime=100)

        def test_rotation_supports_overlap_and_revokes_old_identity(self):
            replacement = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex,
                                                   KeyPurpose.AUTHORITY)
            try:
                new_record = replacement.trust_record(not_before=200, not_after=600)
                new_envelope = replacement.sign_envelope({"epoch": 4}, operation="enroll-host",
                                                        issued_at=250, expires_at=400)
                overlap = TrustCatalogue([self.record, new_record])
                self.assertEqual(self.verify(catalogue=overlap)["epoch"], 3)
                self.assertEqual(self.verify(new_envelope, overlap)["epoch"], 4)
                rotated = TrustCatalogue([dict(self.record, revoked=True), new_record])
                with self.assertRaises(VerificationError):
                    self.verify(catalogue=rotated)
                self.assertEqual(self.verify(new_envelope, rotated)["epoch"], 4)
            finally:
                replacement.delete_disposable_for_test()

        def test_strict_json_and_no_signed_test_only_domain(self):
            for payload in ({"value": float("nan")}, {1: "numeric key"}, {"value": object()}):
                with self.subTest(payload=repr(payload)), self.assertRaises(KeyProviderError):
                    self.key.sign_envelope(payload, operation="enroll-host", issued_at=200,
                                           expires_at=400)
            altered = dict(self.envelope, extra="unsigned")
            with self.assertRaises(VerificationError):
                self.verify(altered)

        def test_valid_native_signature_cannot_authorize_test_only_envelope(self):
            # Sign the forbidden header deliberately to prove the production mode
            # check rejects even cryptographically authentic TEST_ONLY content.
            from agenthub_host.keys import _canonical, _DOMAIN
            altered = dict(self.envelope, mode="TEST_ONLY")
            altered.pop("signature")
            digest = hashlib.sha256(_DOMAIN + _canonical(altered)).digest()
            signature, size = ctypes.create_string_buffer(64), ctypes.c_uint32()
            status = self.key._cng.ncrypt.NCryptSignHash(
                self.key._key, None, digest, 32, signature, 64, ctypes.byref(size), 0)
            self.assertEqual(status, 0)
            self.assertEqual(size.value, 64)
            altered["signature"] = base64.b64encode(signature.raw).decode("ascii")
            with self.assertRaisesRegex(VerificationError, "domain"):
                self.verify(altered)

        def test_host_role_has_separate_key_and_authority_cannot_replace_it(self):
            host = CngKeyProvider.provision(self.name, KeyPurpose.HOST)
            try:
                host_record = host.trust_record(not_before=100, not_after=500)
                host_envelope = host.sign_envelope({"worker": "disposable"},
                                                  operation="launch-worker",
                                                  issued_at=200, expires_at=400)
                both = TrustCatalogue([self.record, host_record])
                self.assertNotEqual(host_record["key_id"], self.record["key_id"])
                self.assertEqual(self.verify(host_envelope, both, purpose=KeyPurpose.HOST,
                                             operation="launch-worker")["worker"], "disposable")
                with self.assertRaises(VerificationError):
                    self.verify(host_envelope, both, operation="launch-worker")
                with self.assertRaises(VerificationError):
                    self.verify(catalogue=both, purpose=KeyPurpose.HOST)
            finally:
                host.delete_disposable_for_test()

    class FailClosedTests(unittest.TestCase):
        def test_non_windows_provision_and_open_fail_closed(self):
            with patch("agenthub_host.keys.sys.platform", "linux"):
                for method in (CngKeyProvider.open, CngKeyProvider.provision):
                    with self.assertRaises(KeyProviderError):
                        method("disposable-test-" + uuid.uuid4().hex, KeyPurpose.HOST)
