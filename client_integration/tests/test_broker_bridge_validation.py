# -*- coding: utf-8 -*-
"""Bridge 的离线输入校验测试：所有路径必须在启动任何进程之前被拒绝。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import _test_support as support


class TestPrepareValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.exe = cls.root / "fake_client.exe"
        cls.exe.write_bytes(b"MZ\x00offline-fake-client-binary")
        cls.cwd = cls.root / "work"
        cls.cwd.mkdir()
        cls.bridge = support.broker_bridge.Task27HostBrokerBridge(
            root=cls.root / "broker",
            state_root=cls.root / "state",
            executor_sid="S-1-5-21-TEST",
            executor_identity="PERSONAL_LOCAL\\tester")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _request(self, **overrides):
        request = {
            "schema": "agenthub.launch-request/1",
            "execution_tier": "TEST_ONLY", "execution_mode": "TEST_ONLY",
            "test_only": True, "real_mode": False, "production_eligible": False,
            "argv": [str(self.exe), "--flag"],
            "cwd": str(self.cwd),
            "env": {},
            "timeout_seconds": 30,
            "task_id": "T-VALIDATION",
            "attempt_id": "T-VALIDATION-a1",
            "plan_id": "PL-LOCAL",
            "step_id": "ST-1",
            "run_id": "RUN-VALIDATION",
            "client_id": "opencode-cli",
            "adapter_id": "opencode-cli-adapter",
        }
        request.update(overrides)
        return request

    def _assert_refused(self, request, *, reason_code=None, detail=None):
        response = self.bridge.prepare(request)
        self.assertEqual(response.get("state"), "REFUSED", response)
        self.assertEqual(response.get("reason_code"),
                         reason_code or "LAUNCH_BROKER_REFUSED", response)
        if detail is not None:
            self.assertIn(detail, response.get("detail") or "")
        return response

    # ------------------------------------------------------------- schema/argv
    def test_non_dict_request_refused(self):
        self._assert_refused(None, detail="wrong launch request schema")

    def test_wrong_schema_refused(self):
        self._assert_refused(self._request(schema="agenthub.launch-request/2"),
                             detail="wrong launch request schema")

    def test_missing_or_elevated_tier_refused(self):
        missing = self._request()
        del missing["execution_tier"]
        for request in (missing, self._request(execution_tier="REAL_LOW_PRIVILEGE"),
                        self._request(production_eligible=True)):
            self._assert_refused(request, reason_code="EXECUTION_TIER_MISMATCH")

    def test_argv_not_list_refused(self):
        self._assert_refused(self._request(argv="not-a-list"),
                             detail="argv must be a non-empty absolute list")

    def test_argv_empty_refused(self):
        self._assert_refused(self._request(argv=[]),
                             detail="argv must be a non-empty absolute list")

    def test_argv_first_item_not_string_refused(self):
        self._assert_refused(self._request(argv=[123]),
                             detail="argv must be a non-empty absolute list")

    # ------------------------------------------------- executable / cwd
    def test_nonexistent_executable_refused(self):
        self._assert_refused(self._request(argv=[str(self.root / "missing.exe")]),
                             detail="executable or cwd is unavailable")

    def test_directory_as_executable_refused(self):
        self._assert_refused(self._request(argv=[str(self.cwd)]),
                             detail="executable or cwd is unavailable")

    def test_missing_cwd_refused(self):
        self._assert_refused(self._request(cwd=str(self.root / "no-such-dir")),
                             detail="executable or cwd is unavailable")

    # ------------------------------------------- frozen TASK27 binding checks
    def test_argv_item_with_control_character_refused(self):
        # 文件路径无法包含换行，但后续 argv 可以；Binding.validate_argv 必须拒绝。
        response = self._assert_refused(
            self._request(argv=[str(self.exe), "bad\narg"]),
            reason_code="LAUNCH_SCHEMA_INVALID")
        self.assertIn("control characters", response.get("detail") or "")

    def test_forbidden_env_key_refused(self):
        response = self._assert_refused(
            self._request(env={"PYTHONPATH": str(self.root)}),
            reason_code="ENV_FORBIDDEN_KEY")
        self.assertIn("forbidden environment key", response.get("detail") or "")

    def test_reserved_env_key_refused(self):
        self._assert_refused(
            self._request(env={"AH_GRANT_TOKEN": "x"}),
            reason_code="ENV_FORBIDDEN_KEY")

    def test_timeout_out_of_range_refused(self):
        response = self._assert_refused(
            self._request(timeout_seconds=3601), reason_code="TIMEOUT_INVALID")
        self.assertIn("timeout must be in", response.get("detail") or "")

    def test_missing_identity_fields_refused_before_launch(self):
        # Binding 校验通过后，缺少 plan/step/run/attempt 会在 prepare_launch 前被拒。
        request = self._request()
        for key in ("plan_id", "step_id", "run_id", "attempt_id"):
            request.pop(key)
        response = self.bridge.prepare(request)
        self.assertEqual(response.get("state"), "REFUSED", response)
        self.assertEqual(self.bridge.prepared, {})

    # -------------------------------------------------- other broker operations
    def test_start_without_host_authorization_refused(self):
        response = self.bridge.start({})
        self.assertEqual(response.get("state"), "NOT_STARTED")
        self.assertEqual(response.get("reason_code"), "LAUNCH_BROKER_REFUSED")
        self.assertFalse(response.get("started"))
        self.assertEqual(self.bridge.launches, {})

    def test_poll_unknown_launch_is_unknown(self):
        response = self.bridge.poll({"launch_id": "L-NOT-FOUND"})
        self.assertEqual(response.get("state"), "UNKNOWN")
        self.assertEqual(response.get("reason_code"), "UNKNOWN_REQUIRES_RECONCILE")
        self.assertFalse(response.get("started"))

    def test_verify_launch_fact_rejects_unknown_grant(self):
        self.assertFalse(self.bridge.verify_launch_fact({"grant_id": "GRANT-MISSING"}))

    def test_verify_launch_fact_rejects_malformed_response(self):
        for value in (None, {}, [], {"grant_id": None}, "not-a-dict"):
            with self.subTest(value=value):
                self.assertFalse(self.bridge.verify_launch_fact(value))

    def test_doctor_reports_real_process_and_verified_fact(self):
        report = self.bridge.doctor()
        self.assertEqual(report["status"], "READY")
        self.assertEqual(report["host_fact_verification"], "VERIFIED")
        self.assertIs(report["test_only"], False)
        self.assertIs(report["real_client_process"], True)
        self.assertEqual(self.bridge.prepared, {})


if __name__ == "__main__":
    unittest.main()
