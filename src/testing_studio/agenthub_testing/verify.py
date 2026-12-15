# -*- coding: utf-8 -*-
"""Three independent verdicts.

* task_status      — did the test task itself run to a complete, evidenced end?
* dut_status       — did the program under test conform to the spec?
* defect_discovery — did we obtain at least one reproducible defect?

A failing DUT is not a failed test task.  A clean DUT is not a failed test task
either; it may mean the suite found nothing.
"""
from __future__ import annotations

from typing import Any, Dict, List


TERMINAL = ("PASS", "FAIL", "BLOCKED")


def _check_ok(check: Dict[str, Any]) -> bool:
    status = check.get("status")
    if status in ("PASS", "SKIPPED"):
        return True
    if status == "BLOCKED":
        return bool(check.get("reason"))
    return False


def tri_state(summary: Dict[str, Any], plan_cases: List[Dict[str, Any]]) -> Dict[str, Any]:
    results = summary.get("results") or []
    checks = summary.get("tool_checks") or []
    planned = len(plan_cases)
    accounted = [r for r in results if r.get("status") in TERMINAL]
    errors = [r for r in results if r.get("status") == "ERROR"]
    fails = [r for r in results if r.get("status") == "FAIL"]
    passes = [r for r in results if r.get("status") == "PASS"]
    checks_bad = [c for c in checks if not _check_ok(c)]
    complete = len(accounted) == planned and planned > 0
    task_ok = complete and not errors and not checks_bad
    if task_ok:
        task_status = "SUCCESS"
    elif not complete or errors:
        task_status = "INCOMPLETE"
    else:
        task_status = "FAILED"
    if fails:
        dut_status = "FAIL"
    elif passes:
        dut_status = "PASS"
    elif accounted:
        dut_status = "UNKNOWN"
    else:
        dut_status = "NOT_TESTED"
    discovery = "PENDING_ANALYSIS" if fails else "NONE_FOUND"
    return {
        "task_status": task_status,
        "dut_status": dut_status,
        "defect_discovery": discovery,
        "task_detail": {
            "planned_cases": planned, "accounted_cases": len(accounted),
            "executor_errors": len(errors), "tool_check_problems": len(checks_bad),
            "note": "任务成功只表示计划已执行且证据齐全，不表示被测程序通过。",
        },
        "dut_detail": {
            "pass": len(passes), "fail": len(fails),
            "blocked": len([r for r in results if r.get("status") == "BLOCKED"]),
            "note": "被测程序通过与否只看协议用例结果。",
        },
        "defect_detail": {
            "note": "若存在失败用例，需经最小复现与稳定性验证后才记为发现成功。"
        },
    }


def finalize_discovery(summary: Dict[str, Any], defects: List[Dict[str, Any]]) -> Dict[str, Any]:
    state = summary.setdefault("tri_state", {})
    confirmed = [d for d in defects if d.get("status") == "CONFIRMED"]
    tentative = [d for d in defects if d.get("status") == "TENTATIVE"]
    if confirmed:
        state["defect_discovery"] = "SUCCESS"
    elif tentative:
        state["defect_discovery"] = "TENTATIVE"
    elif summary.get("counts", {}).get("fail"):
        state["defect_discovery"] = "UNCONFIRMED"
    else:
        state["defect_discovery"] = "NONE_FOUND"
    detail = state.setdefault("defect_detail", {})
    detail.update({
        "confirmed": len(confirmed), "tentative": len(tentative),
        "total": len(defects),
        "note": "发现成功要求缺陷可重复复现，不依赖预置答案。",
    })
    return state
