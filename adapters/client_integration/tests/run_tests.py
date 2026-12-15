# -*- coding: utf-8 -*-
"""统一离线测试入口。

运行：python tests/run_tests.py
输出：tests/TEST_RESULTS.json 与 tests/test_raw.log
不启动真实客户端、不读取凭据、不修改系统权限。
"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
for _path in (str(ROOT), str(TESTS), str(ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

# 测试开发过程中出现的首次失败记录，按 team-lead 要求保留失败痕迹。
# 源码拒绝行为均正确，问题都在测试预期；记录随结果文件一同重新生成。
HISTORICAL_FAILURES = [
    {
        "test": ("test_broker_bridge_validation.TestPrepareValidation."
                 "test_argv_item_with_control_character_refused"),
        "first_failure": {
            "expected": "reason_code == 'SCHEMA_INVALID'",
            "actual": "reason_code == 'LAUNCH_SCHEMA_INVALID', "
                      "detail='LAUNCH_SCHEMA_INVALID: argv item contains control characters'",
            "cause": ("测试期望写错：vendor/task27_src/launch_broker/errors.py:13 定义 "
                      "SCHEMA_INVALID = 'LAUNCH_SCHEMA_INVALID'；binding.py:73-74 正确拒绝 "
                      "argv 中的控制字符。源码拒绝行为正确。"),
        },
        "correction": ("将断言 reason_code 改为 LAUNCH_SCHEMA_INVALID，并保留对 "
                       "'control characters' detail 的校验。"),
        "status": "FIXED",
    },
    {
        "test": "test_pipeline.TestCollectSummary.test_flattened_summary",
        "first_failure": {
            "expected": "collect_summary 扁平化结果不含 reconcile 字段",
            "actual": "多出 reconcile_status=None 与 reconcile_reason_code=None",
            "cause": ("测试编写期间 src/client_integration/pipeline.py:213-214 被并行更新，"
                      "新增 reconcile 字段扁平化；测试预期未同步。源码行为正确。"),
        },
        "correction": ("按当前源码补齐两个字段的预期，并新增 "
                       "test_reconcile_fields_are_flattened 覆盖。"),
        "status": "FIXED",
    },
]


class Tee:
    """同时写入 stdout 与内存日志缓冲。"""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


class RecordingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cases = []

    @staticmethod
    def _name(test):
        return test.id()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.cases.append({"name": self._name(test), "status": "PASS"})

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.cases.append({"name": self._name(test), "status": "FAIL",
                           "detail": self._exc_info_to_string(err, test)})

    def addError(self, test, err):
        super().addError(test, err)
        self.cases.append({"name": self._name(test), "status": "ERROR",
                           "detail": self._exc_info_to_string(err, test)})

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.cases.append({"name": self._name(test), "status": "SKIP",
                           "detail": reason})

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.cases.append({"name": self._name(test), "status": "PASS"})

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.cases.append({"name": self._name(test), "status": "FAIL",
                           "detail": "unexpected success"})


def main():
    log_buffer = io.StringIO()
    suite = unittest.TestLoader().discover(
        start_dir=str(TESTS), pattern="test_*.py", top_level_dir=str(TESTS))
    runner = unittest.TextTestRunner(
        stream=Tee(sys.stdout, log_buffer), verbosity=2, resultclass=RecordingResult)
    result = runner.run(suite)

    total = result.testsRun
    passed = sum(1 for case in result.cases if case["status"] == "PASS")
    failed = len(result.failures)
    errors = len(result.errors)
    skipped = len(result.skipped)
    payload = {
        "schema": "agenthub.client-integration.test-results/1",
        "total": total,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "all_ok": failed == 0 and errors == 0,
        "cases": result.cases,
        "history": HISTORICAL_FAILURES,
        "raw_log": "tests/test_raw.log",
    }
    (TESTS / "TEST_RESULTS.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (TESTS / "test_raw.log").write_text(log_buffer.getvalue(), encoding="utf-8")

    print("\n总计 %d | 通过 %d | 失败 %d | 错误 %d | 跳过 %d" % (
        total, passed, failed, errors, skipped))
    print("结果文件: tests/TEST_RESULTS.json, 原始日志: tests/test_raw.log")
    return 0 if payload["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
