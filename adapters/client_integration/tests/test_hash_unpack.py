# -*- coding: utf-8 -*-
"""回归测试：sha256_file() 返回 (sha256, size) 元组必须被解包后比较。

历史 bug：broker_bridge._refresh_evidence() 与 _collect_declared_artifacts()
把 sha256_file() 的返回值当字符串用，导致「元组 == 摘要字符串」恒为 False，
最终证据哈希永远不匹配、终态被降级为 UNKNOWN。
"""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

import _test_support as support


class TestSha256FileContract(unittest.TestCase):
    """锁定两个同名但返回形状不同的 sha256_file 契约。"""

    def test_binding_sha256_file_returns_tuple(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "payload.bin"
            data = b"abc\x00def" * 100
            path.write_bytes(data)

            value = support.broker_sha256_file(str(path))

            self.assertIsInstance(value, tuple)
            self.assertEqual(len(value), 2)
            digest, size = value
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
            self.assertEqual(size, len(data))
            self.assertIsInstance(digest, str)
            self.assertIsInstance(size, int)
            # 回归锚点：未解包的元组永远不等于摘要字符串——这正是原 bug 的根因。
            self.assertNotEqual(value, digest)

    def test_worker_storage_sha256_file_returns_str(self):
        """对比：agenthub_workers.storage.sha256_file 返回的是字符串。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "payload.bin"
            data = b"worker-side"
            path.write_bytes(data)

            value = support.worker_sha256_file(path)

            self.assertIsInstance(value, str)
            self.assertEqual(value, hashlib.sha256(data).hexdigest())
            self.assertNotIsInstance(value, tuple)


class TestEvidenceHashUnpackRegression(unittest.TestCase):
    """直接调用真实 broker_bridge 的证据方法，用桩对象代替 broker。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.run_root = self.root / "run"
        self.work = self.run_root / "work"
        self.outputs_src = self.work / "outputs"
        self.outputs_src.mkdir(parents=True)

        self.stdout_data = b"client stdout line\n"
        self.broker_stdout = self.run_root / "broker_stdout.log"
        self.adapter_stdout = self.run_root / "stdout.log"
        self.broker_stdout.write_bytes(self.stdout_data)
        self.adapter_stdout.write_bytes(self.stdout_data)
        self.expected = hashlib.sha256(self.stdout_data).hexdigest()

        self.stub = support.BridgeStub()
        self.record = {
            "launch_id": "L-UNPACK-TEST",
            "broker_stdout_path": str(self.broker_stdout),
            "stdout_path": str(self.adapter_stdout),
            "broker_stderr_path": None,
            "stderr_path": None,
            "adapter_cwd": str(self.work),
        }

    def tearDown(self):
        self._tmp.cleanup()

    def _refresh(self, outcome):
        return support.broker_bridge.Task27HostBrokerBridge._refresh_evidence(
            self.stub, self.record, outcome)

    def test_refresh_evidence_match_after_unpack(self):
        """修复后：实际哈希是字符串，与 outcome 中的字符串摘要相等。"""
        checks = self._refresh({"stdout_sha256": self.expected})

        self.assertIn("stdout", checks)
        self.assertEqual(checks["stdout"]["match"], True)
        self.assertIsInstance(checks["stdout"]["sha256"], str)
        self.assertEqual(checks["stdout"]["sha256"], self.expected)

    def test_refresh_evidence_mismatch_still_detected(self):
        checks = self._refresh({"stdout_sha256": "0" * 64})
        self.assertEqual(checks["stdout"]["match"], False)
        self.assertEqual(checks["stdout"]["sha256"], self.expected)

    def test_refresh_evidence_missing_source_is_skipped(self):
        record = dict(self.record, broker_stdout_path=str(self.root / "missing.log"))
        checks = support.broker_bridge.Task27HostBrokerBridge._refresh_evidence(
            self.stub, record, {"stdout_sha256": self.expected})
        self.assertEqual(checks, {})

    def test_collect_artifacts_records_string_hashes(self):
        """修复后：moved[].sha256 必须是字符串，而不是 (sha256, size) 元组。"""
        data = b'{"schema":"agenthub.client-integration.artifact/1"}\n'
        (self.outputs_src / "artifact.json").write_bytes(data)

        result = support.broker_bridge.Task27HostBrokerBridge._collect_declared_artifacts(
            self.stub, self.record)

        self.assertEqual(result["reason_code"], "OK")
        self.assertEqual(len(result["moved"]), 1)
        item = result["moved"][0]
        self.assertEqual(item["path"], "artifact.json")
        self.assertIsInstance(item["sha256"], str)
        self.assertEqual(item["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(item["bytes"], len(data))
        self.assertEqual((self.run_root / "outputs" / "artifact.json").read_bytes(), data)
        self.assertEqual(self.stub.calls[-1]["op"], "collect_artifacts")

    def test_collect_artifacts_no_artifacts(self):
        result = support.broker_bridge.Task27HostBrokerBridge._collect_declared_artifacts(
            self.stub, self.record)
        self.assertEqual(result, {"moved": [], "reason_code": "NO_ARTIFACTS"})

    def test_collect_artifacts_work_dir_unavailable(self):
        record = dict(self.record, adapter_cwd=str(self.root / "missing-work"))
        result = support.broker_bridge.Task27HostBrokerBridge._collect_declared_artifacts(
            self.stub, record)
        self.assertEqual(result["reason_code"], "WORK_DIR_UNAVAILABLE")
        self.assertEqual(result["moved"], [])


if __name__ == "__main__":
    unittest.main()
