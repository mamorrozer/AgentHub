# -*- coding: utf-8 -*-
"""离线回归：取消后 reconcile/poll 不再把整数 1 的 started 误判为 NOT_STARTED。

不启动真实进程、不读取凭据、不重放任何真实客户端请求：Host 的全部方法都用
monkeypatch 替换，只有 bridge 自身的状态机被测试。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from client_integration import bootstrap  # noqa: F401,E402
from client_integration import broker_bridge  # noqa: E402
from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402


class _FakeBackend:
    backend_id = "FAKE-OFFLINE-BACKEND"


class TestCancelReconcileRegression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        with patch.object(broker_bridge, "_backend", return_value=_FakeBackend()):
            self.bridge = Task27HostBrokerBridge(
                root=self.base / "bridge", state_root=self.base / "state")
        self.launch_id = "LAUNCH-OFFLINE-CANCEL-1"
        self.handle = {"launch_id": self.launch_id}
        self.bridge.launches[self.launch_id] = {
            "launch_id": self.launch_id,
            "stdout_path": str(self.base / "stdout.log"),
            "stderr_path": str(self.base / "stderr.log"),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_unconfirmed_tree_does_not_confirm_cancel(self):
        from unittest.mock import Mock
        control = Mock()
        control.tree_state.return_value = (1, False, "test")
        self.bridge.host._controls[self.launch_id] = control
        with patch.object(self.bridge.host.store, "get_launch", return_value={"started": 1}):
            response = self.bridge.cancel(self.handle)
        self.assertEqual(response["state"], "UNKNOWN")
        self.assertNotIn(self.launch_id, self.bridge.cancelled_launches)
        self.assertIs(self.bridge.host._controls[self.launch_id], control)

    def _confirm_cancel(self):
        cancelled = {"status": "CANCELLED", "state": "CANCELLED",
                     "launch_id": self.launch_id, "started": True,
                     "detail": "backend process tree terminated on operator request"}
        with patch.object(self.bridge.host, "cancel", return_value=cancelled):
            response = self.bridge.cancel(self.handle)
        self.assertEqual(response["status"], "CANCELLED", response)
        self.assertIn(self.launch_id, self.bridge.cancelled_launches)
        return response

    def test_cancel_then_reconcile_returns_cancelled_not_not_started(self):
        """核心回归：SQLite 整数 started=1 曾经落进 NOT_STARTED 分支。"""
        self._confirm_cancel()
        host_status = {"launch": {"launch_id": self.launch_id, "started": 1},
                       "outcome": None}
        with patch.object(self.bridge.host, "status", return_value=host_status), \
             patch.object(self.bridge.host, "reattach",
                          side_effect=AssertionError("reattach must not be called")) as reattach:
            result = self.bridge.reconcile(self.handle)
        self.assertEqual(result["state"], "CANCELLED", result)
        self.assertEqual(result["reason_code"], "CANCELLED_CONFIRMED_BY_BRIDGE")
        self.assertIs(result["outcome_fact_present"], False)
        self.assertIn("outcome fact", result["detail"])
        reattach.assert_not_called()

    def test_cancel_then_poll_does_not_fabricate_an_outcome(self):
        self._confirm_cancel()
        with patch.object(self.bridge.store, "get_outcome", return_value=None), \
             patch.object(self.bridge.host, "monitor",
                          side_effect=AssertionError("monitor must not be called")) as monitor:
            result = self.bridge.poll(self.handle)
        self.assertEqual(result["state"], "CANCELLED", result)
        self.assertEqual(result["reason_code"], "CANCELLED_CONFIRMED_BY_BRIDGE")
        self.assertIs(result["outcome_fact_present"], False)
        monitor.assert_not_called()

    def test_reconcile_accepts_integer_and_string_started_flags(self):
        """没有取消标记时，整数 1 / 字符串 '1' 仍应走 reattach 而不是 NOT_STARTED。"""
        for flag in (1, "1", "true", True):
            with self.subTest(flag=flag):
                status = {"launch": {"launch_id": self.launch_id, "started": flag},
                          "outcome": None}
                receipt = {"status": "OUTCOME", "exit_code": 0,
                           "fact_sha256": "offline-fact-sha"}
                with patch.object(self.bridge.host, "status", return_value=status), \
                     patch.object(self.bridge.host, "reattach", return_value=receipt):
                    result = self.bridge.reconcile(self.handle)
                self.assertEqual(result["state"], "EXITED", result)
                self.assertNotEqual(result.get("reason_code"), "LAUNCH_NOT_STARTED")

    def test_reconcile_still_reports_not_started_for_zero_flag(self):
        status = {"launch": {"launch_id": self.launch_id, "started": 0},
                  "outcome": None}
        with patch.object(self.bridge.host, "status", return_value=status):
            result = self.bridge.reconcile(self.handle)
        self.assertEqual(result["state"], "NOT_STARTED", result)
        self.assertEqual(result["reason_code"], "LAUNCH_NOT_STARTED")

    def test_real_outcome_fact_wins_over_cancel_marker(self):
        """Host 真有 outcome fact 时按事实结算，本地取消标记不伪造也不覆盖。"""
        self._confirm_cancel()
        outcome = {"outcome": "OK", "exit_code": 0, "timed_out": False,
                   "fact_sha256": "real-outcome-fact-sha"}
        status = {"launch": {"launch_id": self.launch_id, "started": 1},
                  "outcome": outcome}
        receipt = {"status": "OUTCOME", "exit_code": 0, "code": "OK",
                   "fact_sha256": "real-outcome-fact-sha"}
        with patch.object(self.bridge.host, "status", return_value=status), \
             patch.object(self.bridge.host, "monitor", return_value=receipt):
            result = self.bridge.reconcile(self.handle)
        self.assertEqual(result["state"], "EXITED", result)
        self.assertEqual(result["outcome_fact_sha256"], "real-outcome-fact-sha")


if __name__ == "__main__":
    unittest.main(verbosity=2)
