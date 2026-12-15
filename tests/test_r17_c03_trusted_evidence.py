"""R17-C03 回归：可信身份与执行证据。

覆盖：
* B07 F8：LIGHTWEIGHT owner 双 None epoch 绕过
* A12-005B：调用方自填 test_only=False + REAL_VERIFIED + 任意 evidence 伪造
* 过期审批 / 跨项目身份 / 缺失 epoch / 缺签名 / 伪造签名 / 产物篡改
* TEST_ONLY 合成路径兼容（execution_verified 恒 False）
* 合法 host-attested evidence 才能升级为 REAL_VERIFIED

全部为 SYNTHETIC：不发起真实 Provider 请求，不修改真实授权。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from agenthub_workers.key_provider import _import_broker_crypto

from agenthub_orchestration import (
    ContractValidationError,
    ExecutionEvidenceError,
    HostAttempt,
    SharedControlPlane,
    WorkerExecutor,
    issue_execution_attestation,
    make_result_contract,
    validate_result_contract,
    validate_task_contract,
    verify_execution_attestation,
    verification_from_attestation,
)
from agenthub_orchestration.evidence import (
    EVIDENCE_ARTIFACT_MISMATCH,
    EVIDENCE_EPOCH_REQUIRED,
    EVIDENCE_EXPIRED,
    EVIDENCE_IDENTITY_MISMATCH,
    EVIDENCE_PROJECT_MISMATCH,
    EVIDENCE_REQUIRED,
    EVIDENCE_SCHEME_INVALID,
    EVIDENCE_SIGNATURE_INVALID,
    EVIDENCE_KEY_MISMATCH,
    public_key_adapter,
)
import agenthub_orchestration.evidence as evidence_mod
from tests.test_r17_orchestration_core import _sample_identity, _sample_task


def _signing_key():
    _, SigningKey = _import_broker_crypto()
    return SigningKey.generate(mode="LOCAL_TRUSTED_OWNER")


class TestAuthorityEpoch(unittest.TestCase):
    """B07 F8：非 TEST_ONLY 执行必须绑定非空 epoch。"""

    def test_lightweight_owner_double_none_epoch_rejected(self):
        task = _sample_task(operation="start")
        task["authority"]["execution_tier"] = "LOCAL_TRUSTED_OWNER"
        task["authority"]["approval_epoch"] = None
        with self.assertRaises(ContractValidationError) as ctx:
            validate_task_contract(task)
        self.assertEqual(ctx.exception.reason_code, "APPROVAL_EPOCH_REQUIRED")

    def test_real_low_privilege_double_none_epoch_rejected(self):
        task = _sample_task(operation="start")
        task["authority"]["execution_tier"] = "REAL_LOW_PRIVILEGE"
        task["authority"]["approval_epoch"] = None
        with self.assertRaises(ContractValidationError) as ctx:
            validate_task_contract(task)
        self.assertEqual(ctx.exception.reason_code, "APPROVAL_EPOCH_REQUIRED")

    def test_test_only_none_epoch_still_allowed(self):
        task = _sample_task(operation="start")
        task["authority"]["execution_tier"] = "TEST_ONLY"
        task["authority"]["approval_epoch"] = None
        validated = validate_task_contract(task)
        self.assertIsNone(validated["authority"]["approval_epoch"])

    def test_owner_execution_with_double_none_epoch_is_blocked(self):
        """原始 F8 复现：grant.current_epoch=None + approval_epoch=None 不得 dispatch。"""
        with tempfile.TemporaryDirectory() as td:
            os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
            os.environ["AGENTHUB_TEST_DATA_ROOT"] = td
            from agenthub_orchestration.runtime import WorkerExecutor
            from agenthub_workers import trust_policy
            proj = Path(td) / "proj"
            proj.mkdir()
            task = _sample_task(operation="start")
            task["authority"]["execution_tier"] = "LOCAL_TRUSTED_OWNER"
            task["authority"]["approval_epoch"] = None
            task["payload"]["expected_artifacts"] = ["result.json"]
            grant = HostAttempt(task, "codex/gpt-6.1-sol", None)
            runtime = WorkerExecutor(proj, lookup=lambda _: grant, bindings=lambda: {},
                                     control_plane=SharedControlPlane())
            calls = []

            def fake_request(self, task, binding, test):
                return dict(task["identity"], project=str(proj), model=task["target"]["model_id"],
                            execution_tier=task["authority"]["execution_tier"],
                            expected_artifacts=["result.json"])

            def fake_worker(request, **kwargs):
                calls.append(request["task_id"])
                return {"status": "RESULT_READY"}

            with patch.object(WorkerExecutor, "_request", fake_request), \
                 patch("agenthub_orchestration.dispatch.execute_owner_step", fake_worker):
                try:
                    result = runtime.execute("TASK-001", caller_id="leader-main",
                                             layer="LIGHTWEIGHT_INVOKE")
                except ContractValidationError as exc:
                    result = {"reason_code": exc.reason_code}
            # F8 修复后：validate_task_contract 直接 fail-closed，dispatch 不被调用。
            self.assertEqual(len(calls), 0, "F8: dispatch must not run with double-None epoch")
            self.assertEqual(result.get("reason_code"), "APPROVAL_EPOCH_REQUIRED")


class TestForgedVerification(unittest.TestCase):
    """A12-005B：调用方不能自证 REAL_VERIFIED。"""

    def test_caller_forged_real_verified_rejected(self):
        forged = {
            "execution_verified": True,
            "auto_executable": True,
            "production_eligible": True,
            "evidence_tier": "REAL_VERIFIED",
        }
        with self.assertRaises(ContractValidationError) as ctx:
            make_result_contract(
                layer="LIGHTWEIGHT_INVOKE", operation="poll", status="RESULT_READY",
                reason_code="OK", identity=_sample_identity(), adapter_id="a12-forger",
                verification=forged,
                evidence=[{"note": "caller supplied, not independently verified"}],
                test_only=False,
            )
        self.assertEqual(ctx.exception.reason_code, "UNVERIFIED_CLAIM_FORBIDDEN")

    def test_caller_forged_real_verified_with_test_only_false_rejected(self):
        """即使 test_only=False + JSON 格式完全正确，也不能自证。"""
        forged = {
            "execution_verified": True,
            "auto_executable": False,
            "production_eligible": False,
            "evidence_tier": "REAL_VERIFIED",
        }
        with self.assertRaises(ContractValidationError) as ctx:
            make_result_contract(
                layer="FULL_GOVERNANCE", operation="poll", status="RESULT_READY",
                reason_code="OK", identity=_sample_identity(), adapter_id="forger-2",
                verification=forged, evidence=[{"sha256": "a" * 64, "path": "x", "bytes": 1}],
                test_only=False,
            )
        self.assertEqual(ctx.exception.reason_code, "UNVERIFIED_CLAIM_FORBIDDEN")

    def test_synthetic_path_stays_unverified(self):
        result = make_result_contract(
            layer="LIGHTWEIGHT_INVOKE", operation="poll", status="RESULT_READY",
            reason_code="OK", identity=_sample_identity(), adapter_id="synthetic",
            test_only=True, evidence=[{"path": "out.txt", "sha256": "abc", "bytes": 3}],
        )
        self.assertEqual(result["verification"]["evidence_tier"], "SYNTHETIC")
        self.assertFalse(result["verification"]["execution_verified"])
        self.assertFalse(result["verification"]["production_eligible"])
        validate_result_contract(result)  # 兼容旧接口


class TestEvidenceVerification(unittest.TestCase):
    """权威签名证据的正反例。"""

    def setUp(self):
        self.key = _signing_key()
        self.public = public_key_adapter(self.key)
        # 合成环境：把权威公钥注入验签路径（不触碰真实 trust 授权）。
        self._pk_patch = patch.object(
            evidence_mod, "_authority_public_keys",
            return_value=[(self.key.key_id, self.public)],
        )
        self._pk_patch.start()
        self.addCleanup(self._pk_patch.stop)
        self.identity = _sample_identity()
        self.project = str(Path(tempfile.mkdtemp()).resolve())
        self.epoch = "epoch-c03"
        self.artifacts = [{"path": "out.txt", "sha256": "a" * 64, "bytes": 3}]

    def _attestation(self, **overrides):
        kw = dict(
            identity=self.identity, project_root=self.project,
            execution_tier="LOCAL_TRUSTED_OWNER", approval_epoch=self.epoch,
            result_status="RESULT_READY", artifacts=self.artifacts, signing_key=self.key,
        )
        kw.update(overrides)
        return issue_execution_attestation(**kw)

    def _verify(self, attestation, **overrides):
        kw = dict(
            identity=self.identity, project_root=self.project,
            approval_epoch=self.epoch, execution_tier="LOCAL_TRUSTED_OWNER",
            result_status="RESULT_READY", artifacts=self.artifacts, public_key=self.public,
        )
        kw.update(overrides)
        return verify_execution_attestation(attestation, **kw)

    def test_valid_attestation_enables_real_verified(self):
        att = self._attestation()
        body = self._verify(att, return_signed=True)
        # 契约层自验签路径使用 patch 后的权威公钥，无需显式注入。
        verified = verification_from_attestation(body)
        result = make_result_contract(
            layer="LIGHTWEIGHT_INVOKE", operation="start", status="RESULT_READY",
            reason_code="OK", identity=self.identity, adapter_id="host",
            test_only=False, verification=verified, evidence=self.artifacts,
            attestation=body,
        )
        self.assertTrue(result["verification"]["execution_verified"])
        self.assertEqual(result["verification"]["evidence_tier"], "REAL_VERIFIED")
        validate_result_contract(result, attestation=body)

    def test_missing_signature_rejected(self):
        att = self._attestation()
        del att["signature"]
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att)
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_SIGNATURE_INVALID)

    def test_forged_signature_rejected(self):
        att = self._attestation()
        att["signature"] = "A" * 86
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att)
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_SIGNATURE_INVALID)

    def test_stale_approval_epoch_rejected(self):
        att = self._attestation()
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att, approval_epoch="epoch-stale")
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_EPOCH_REQUIRED)

    def test_missing_epoch_in_attestation_rejected(self):
        # 非 TEST_ONLY 的 attestation 在签发时就要求非空 epoch；
        # 绕过签发路径手工构造无 epoch 的 body，验证端也必须拒绝。
        with self.assertRaises(ExecutionEvidenceError) as issue_ctx:
            self._attestation(approval_epoch=None)
        self.assertEqual(issue_ctx.exception.reason_code, EVIDENCE_EPOCH_REQUIRED)
        att = self._attestation()
        del att["approval_epoch"]
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att)
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_SCHEME_INVALID)

    def test_cross_project_attestation_rejected(self):
        att = self._attestation()
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att, project_root=str(Path(tempfile.mkdtemp()).resolve()))
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_PROJECT_MISMATCH)

    def test_cross_project_identity_rejected(self):
        att = self._attestation()
        other = dict(self.identity, task_id="OTHER-999")
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att, identity=other)
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_IDENTITY_MISMATCH)

    def test_tampered_artifact_digest_rejected(self):
        att = self._attestation()
        tampered = [{"path": "out.txt", "sha256": "b" * 64, "bytes": 3}]
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att, artifacts=tampered)
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_ARTIFACT_MISMATCH)

    def test_expired_attestation_rejected(self):
        old = datetime.now(timezone.utc) - timedelta(days=2)
        att = self._attestation(now=old)
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att)
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_EXPIRED)

    def test_untrusted_key_id_rejected(self):
        att = self._attestation()
        att["authority_key_id"] = "rogue-key-id"
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            self._verify(att)
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_KEY_MISMATCH)

    def test_stripped_signature_body_cannot_mint_verified(self):
        """截取已验签 body 去掉签名后，不能再作为 REAL_VERIFIED 凭据。"""
        att = self._attestation()
        body = self._verify(att)  # 无签名 body
        with self.assertRaises(ExecutionEvidenceError) as ctx:
            verification_from_attestation(body)
        self.assertEqual(ctx.exception.reason_code, EVIDENCE_SIGNATURE_INVALID)
        with self.assertRaises(ContractValidationError):
            make_result_contract(
                layer="LIGHTWEIGHT_INVOKE", operation="start", status="RESULT_READY",
                reason_code="OK", identity=self.identity, adapter_id="host",
                test_only=False, verification={
                    "execution_verified": True, "auto_executable": True,
                    "production_eligible": False, "evidence_tier": "REAL_VERIFIED",
                }, evidence=self.artifacts, attestation=body,
            )

    def test_token_for_other_task_cannot_back_this_result(self):
        """为任务 A 签发的合法 token 不能给任务 B 的 result 背书。"""
        other_identity = dict(self.identity, task_id="TASK-OTHER")
        att = self._attestation(identity=other_identity)
        signed = self._verify(att, identity=other_identity, return_signed=True)
        verified = verification_from_attestation(signed)
        with self.assertRaises(ContractValidationError) as ctx:
            make_result_contract(
                layer="LIGHTWEIGHT_INVOKE", operation="start", status="RESULT_READY",
                reason_code="OK", identity=self.identity, adapter_id="host",
                test_only=False, verification=verified, evidence=self.artifacts,
                attestation=signed,
            )
        self.assertEqual(ctx.exception.reason_code, "UNVERIFIED_CLAIM_FORBIDDEN")

    def test_no_attestation_but_claimed_verified_rejected_on_validate(self):
        result = make_result_contract(
            layer="LIGHTWEIGHT_INVOKE", operation="poll", status="RESULT_READY",
            reason_code="OK", identity=self.identity, adapter_id="host",
            test_only=False, evidence=self.artifacts,
        )
        forged = dict(result)
        forged["verification"] = {
            "execution_verified": True,
            "auto_executable": True,
            "production_eligible": False,
            "evidence_tier": "REAL_VERIFIED",
        }
        with self.assertRaises(ContractValidationError) as ctx:
            validate_result_contract(forged)
        self.assertEqual(ctx.exception.reason_code, "UNVERIFIED_CLAIM_FORBIDDEN")


if __name__ == "__main__":
    unittest.main()
