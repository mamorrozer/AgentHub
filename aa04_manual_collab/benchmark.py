# -*- coding: utf-8 -*-
"""Step accounting for the offline workflow benchmark.

Only countable things are reported: steps, characters, command counts.  There is
no wall-clock saving claim (operator speed varies) and no token claim (no
tokenizer receipt).
"""
from __future__ import annotations

from . import SCHEMA_BENCHMARK, util

# One task, one manual round, the ten actions a human repeats today.
MANUAL_STEPS = [
    "定位任务页与最新基线/交接",
    "逐个打开输入文件并阅读",
    "手工裁剪上下文到可粘贴长度",
    "在新对话粘贴上下文并补约束/所有权",
    "手工核对基线摘要与输入哈希",
    "复制回传结果到本地账本",
    "逐条核对 changed files 与所有权",
    "核对依赖是否满足、是否用错基线",
    "判断是否可以进入集成/复核",
    "手工整理下一批可并行清单",
]


def manual_baseline(tasks: list[dict], input_chars: dict) -> dict:
    return {
        "steps_per_task": len(MANUAL_STEPS),
        "tasks": len(tasks),
        "steps": len(MANUAL_STEPS) * len(tasks),
        "rubric": MANUAL_STEPS,
        "input_chars": sum(input_chars.values()),
        "input_files": len(input_chars),
        "note": "按固定动作清单计数，不估算分钟数。",
    }


def aa04_run(commands: list[dict], prompt_chars: int, pack_chars: int,
             tasks: int) -> dict:
    steps = sum(int(item.get("weight", 1)) for item in commands)
    return {
        "steps": steps,
        "commands": commands,
        "prompt_chars": prompt_chars,
        "pack_chars": pack_chars,
        "tasks": tasks,
        "steps_per_task": round(steps / max(1, tasks), 2),
        "note": "weight 表示该命令实际覆盖的人工动作数；weight=0 表示双方共有、不计节省。",
    }


def compare(manual: dict, actual: dict) -> dict:
    saved = manual["steps"] - actual["steps"]
    pct = round(100.0 * saved / manual["steps"], 1) if manual["steps"] else 0.0
    char_pct = (round(100.0 * (manual["input_chars"] - actual["prompt_chars"]) /
                      manual["input_chars"], 1)
                if manual["input_chars"] else 0.0)
    return {
        "steps_saved": saved,
        "steps_saved_pct": pct,
        "chars": {"manual_input": manual["input_chars"],
                  "aa04_prompt": actual["prompt_chars"],
                  "reduction_pct": char_pct},
    }


def build(manifest: dict, manual: dict, actual: dict, checks_doc: dict,
          suggest_doc: dict, pre_checks: dict | None = None,
          extra_detections: dict | None = None, extra: dict | None = None) -> dict:
    saved = compare(manual, actual)
    pre = pre_checks or checks_doc
    doc = {
        "schema": SCHEMA_BENCHMARK,
        "scenario": {
            "batch_id": manifest["batch_id"],
            "tasks": [t["task_id"] for t in manifest["tasks"]],
            "source": "AgentHub EngineeringBacklog（真实待办页）",
            "mode": "offline; manual copy/paste; no model call",
        },
        "manual_baseline": manual,
        "aa04": actual,
        "saved": saved,
        "detections": {
            "dependency_blocks": pre["summary"]["dependency_blocked"],
            "ownership_errors": (checks_doc["summary"]["ownership_errors"] +
                                 int((extra_detections or {}).get("ownership_conflicts", 0))),
            "baseline_problems": (pre["summary"]["baseline_problems"] +
                                  checks_doc["summary"]["baseline_problems"]),
            "rejected_returns": checks_doc["summary"]["rejected"],
            "suggested_parallel_width": suggest_doc["parallel_width"],
        },
        "honesty": {
            "steps": "counted from executed commands",
            "chars": "measured from files/prompts; characters only",
            "tokens": "UNKNOWN (no tokenizer receipt)",
            "model_calls": 0,
            "network_calls": 0,
            "credentials_read": 0,
            "wall_clock": "not claimed",
        },
        "limits": [
            "三个任务都是离线演练；回传结果为确定性 fixture，不代表真实模型质量。",
            "步骤节省只对本清单的 10 个动作有效；流程变化需重算。",
            "没有测量人工阅读时间；不同人差异过大，不伪造分钟数。",
        ],
        "generated_at": util.now_iso(),
    }
    if extra:
        doc["extra"] = extra
    return doc
