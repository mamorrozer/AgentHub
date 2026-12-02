# -*- coding: utf-8 -*-
"""Bridge exposing TASK42 failure classification & bounded repair to AgentHub V1.4."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_ADAPTIVE_ROOT = Path(__file__).resolve().parent
if str(_ADAPTIVE_ROOT) not in sys.path:
    sys.path.insert(0, str(_ADAPTIVE_ROOT))

from adaptive.classify import (  # noqa: E402
    CERTAINTY_DETERMINISTIC,
    parse_pytest,
    parse_unittest,
)

_NO_REPLAY_REASONS = frozenset({
    "LAUNCH_BUDGET_EXHAUSTED",
    "BRIDGE_ERROR",
    "CLIENT_BLOCKED",
    "QUOTA_BLOCKED",
    "QUOTA_EXHAUSTED",
    "UNCERTAIN",
    "UNKNOWN",
})


def plan_repairs(context: dict[str, Any]) -> dict[str, Any]:
    """Classify failed steps deterministically and return safe, bounded repair proposals."""
    mode = str(context.get("mode") or "balanced").strip().lower()
    goal = str(context.get("goal") or "")
    steps = list(context.get("steps") or [])
    failed_ids = set(context.get("failed") or [])

    repairs: list[dict[str, Any]] = []
    for step in steps:
        sid = str(step.get("step_id") or "")
        if sid not in failed_ids:
            continue
        reason = str(step.get("reason_code") or "").upper()
        if any(nr in reason for nr in _NO_REPLAY_REASONS):
            continue

        err_text = str(step.get("error") or "")
        ut = parse_unittest(err_text)
        pt = parse_pytest(err_text)
        failing_cases = [c.get("test_id") for c in (ut.get("cases") or []) + (pt.get("cases") or []) if c.get("test_id")]
        certainty = CERTAINTY_DETERMINISTIC if (err_text.strip() or reason in ("ARTIFACT_MISSING", "TESTS_FAILED")) else "UNKNOWN"
        if certainty != CERTAINTY_DETERMINISTIC:
            continue

        agent = str(step.get("agent") or "local")
        model = str(step.get("model") or "")
        attempt = int(step.get("attempt") or 0) + 1
        if agent == "antigravity" and mode != "fast":
            # Flash-first -> Neon escalation on >=2nd repair attempt
            model = "gemini-4-neon-high" if (attempt >= 2 or mode == "deep") else "gemini-4-hydrogen-high"
        elif agent == "antigravity" and mode == "fast":
            agent = "doubao"
            model = ""

        case_hint = ("；失败用例: " + ", ".join(failing_cases[:5])) if failing_cases else ""
        prompt = (
            f"[TASK42 Bounded Repair #{attempt}] 修复步骤 {sid} ({step.get('title')})。\n"
            f"失败原因: {reason or 'UNKNOWN'}{case_hint}\n"
            f"错误摘要: {err_text[:500] or '无'}\n"
            f"必须写入预期产物: {', '.join(step.get('expected_artifacts') or [])}。\n"
            f"目标: {goal}\n"
            "约束: 禁止删除或跳过测试，禁止修改预期产物之外的文件。"
        )
        repairs.append({
            "step_id": sid,
            "agent": agent,
            "model": model,
            "prompt": prompt,
            "failing_cases": failing_cases[:10],
            "certainty": certainty,
        })

    return {"repairs": repairs, "source": "TASK42_ADAPTIVE"}
