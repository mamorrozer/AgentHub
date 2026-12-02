"""AgentHub V1.4 · 三种智能执行模式。

设计原则
--------
1. 模式只约束四件事：**预算、允许的模型、最大并行、最大修复次数**。
2. 模式不新建调度器。真正的执行仍然是 ``personal.core.dispatch``；
   模式只是把约束写进 ``state.config`` / ``state.budget`` / ``state['v14']``。
3. 任何模式都不会自动开启付费超额、不会自动选择 Opus、不会把 UNKNOWN 当成功。
4. 用户手工指定的模型不会被静默替换；越界的显式模型只记录为 violation，
   由 UI 提示用户确认，而不是偷偷改掉。
"""

from __future__ import annotations

import fnmatch
from datetime import datetime, timezone

SCHEMA = "agenthub.v14.execution-mode/1"

MODES = {
    "fast": {
        "id": "fast",
        "label": "快速",
        "tagline": "低成本模型优先，少审查、少修复",
        "description": "用最少的启动次数把想法变成可运行的产物：实现与测试交给豆包，"
                       "复核由本地确定性完成，不做跨模型审查。",
        "budget": 6,
        "max_parallel": 2,
        "max_repair_rounds": 1,
        "timeout_seconds": 90,
        "review_policy": "local_only",
        "review_policy_label": "仅本地确定性复核",
        "allowed_agents": ["local", "doubao"],
        "allowed_cost_tiers": ["none", "economy"],
        "allowed_models": [
            "doubao (客户端默认模型)",
            "gemini-4-hydrogen-medium",
            "gemini-4-hydrogen-high",
        ],
        "denied_models": ["claude-*", "*opus*", "gemini-4-neon-high"],
        "default_implement_agent": "doubao",
        "default_test_agent": "doubao",
    },
    "balanced": {
        "id": "balanced",
        "label": "平衡",
        "tagline": "实现、测试、复核各司其职（默认模式）",
        "description": "原生 Antigravity 做实现，豆包写测试，本地真实跑测试，"
                       "再做一次跨模型独立审查；出问题时自动修复 2 轮。",
        "budget": 10,
        "max_parallel": 2,
        "max_repair_rounds": 2,
        "timeout_seconds": 150,
        "review_policy": "local_plus_independent",
        "review_policy_label": "本地确定性复核 + 跨模型独立审查",
        "allowed_agents": ["local", "doubao", "antigravity"],
        "allowed_cost_tiers": ["none", "economy", "standard"],
        "allowed_models": [
            "doubao (客户端默认模型)",
            "gemini-4-hydrogen-medium",
            "gemini-4-hydrogen-high",
            "gemini-4-neon-high",
            "claude-sonnet-5-5-medium",
        ],
        "denied_models": ["*opus*"],
        "default_implement_agent": "antigravity",
        "default_test_agent": "doubao",
    },
    "deep": {
        "id": "deep",
        "label": "深度",
        "tagline": "复杂规划、跨模型审查、更充分测试",
        "description": "高推理档实现 + 双路审查（本地确定性 + 跨模型独立），"
                       "并行度更高、修复轮数更多，适合多文件重构、协议/状态机类任务。",
        "budget": 16,
        "max_parallel": 3,
        "max_repair_rounds": 4,
        "timeout_seconds": 240,
        "review_policy": "local_plus_independent",
        "review_policy_label": "本地确定性复核 + 跨模型独立审查（双证据）",
        "allowed_agents": ["local", "doubao", "antigravity"],
        "allowed_cost_tiers": ["none", "economy", "standard"],
        "allowed_models": [
            "doubao (客户端默认模型)",
            "gemini-4-hydrogen-medium",
            "gemini-4-hydrogen-high",
            "gemini-4-neon-high",
            "claude-sonnet-5-5-medium",
        ],
        "denied_models": ["*opus*"],
        "default_implement_agent": "antigravity",
        "default_test_agent": "doubao",
    },
}

DEFAULT_MODE = "balanced"


# --------------------------------------------------------------------------
# 读
# --------------------------------------------------------------------------
def normalize(mode) -> str:
    value = str(mode or "").strip().lower()
    if value in MODES:
        return value
    return DEFAULT_MODE


def get(mode) -> dict:
    return dict(MODES[normalize(mode)])


def describe() -> dict:
    """给面板用的模式目录：预算、允许模型、最大并行、最大修复次数都必须可见。"""
    items = []
    for key in ("fast", "balanced", "deep"):
        spec = MODES[key]
        items.append({
            "mode": key,
            "label": spec["label"],
            "tagline": spec["tagline"],
            "description": spec["description"],
            "budget": spec["budget"],
            "max_parallel": spec["max_parallel"],
            "max_repair_rounds": spec["max_repair_rounds"],
            "timeout_seconds": spec["timeout_seconds"],
            "review_policy": spec["review_policy"],
            "review_policy_label": spec["review_policy_label"],
            "allowed_agents": spec["allowed_agents"],
            "allowed_cost_tiers": spec["allowed_cost_tiers"],
            "allowed_models": spec["allowed_models"],
            "denied_models": spec["denied_models"],
            "is_default": key == DEFAULT_MODE,
        })
    return {
        "schema": SCHEMA,
        "default_mode": DEFAULT_MODE,
        "modes": items,
        "budget_note": "预算 = 该项目允许的真实启动次数上限；不是金额，也不代表已购买额度。",
        "model_note": "允许的模型以原生 agy models 实际返回为准；价格与剩余额度不可得时保持 UNKNOWN。",
    }


# --------------------------------------------------------------------------
# 模型 / Agent 约束
# --------------------------------------------------------------------------
def model_allowed(mode, model) -> bool:
    name = str(model or "").strip()
    if not name or name.upper() == "UNKNOWN":
        return True
    spec = get(mode)
    for pattern in spec["denied_models"]:
        if fnmatch.fnmatch(name.lower(), pattern.lower()):
            return False
    allowed = spec["allowed_models"]
    if name in allowed:
        return True
    for pattern in allowed:
        if "*" in pattern and fnmatch.fnmatch(name.lower(), pattern.lower()):
            return True
    return False


def agent_allowed(mode, agent) -> bool:
    name = str(agent or "").strip().lower()
    if not name or name == "auto":
        return True
    return name in get(mode)["allowed_agents"]


def check_steps(mode, steps) -> dict:
    """返回越界项；只报告，不静默改写用户显式选择。"""
    violations = []
    for step in steps or []:
        sid = str(step.get("step_id") or "")
        agent = str(step.get("agent") or "")
        model = str(step.get("model") or "")
        if agent and not agent_allowed(mode, agent):
            violations.append({"step_id": sid, "field": "agent", "value": agent,
                               "reason": "%s 模式不允许使用 %s" % (normalize(mode), agent)})
        if model and not model_allowed(mode, model):
            violations.append({"step_id": sid, "field": "model", "value": model,
                               "reason": "%s 模式不允许使用 %s" % (normalize(mode), model)})
    return {"ok": not violations, "mode": normalize(mode), "violations": violations}


# --------------------------------------------------------------------------
# 写（只写 state，不动调度）
# --------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def limits(mode) -> dict:
    spec = get(mode)
    return {
        "budget": spec["budget"],
        "max_parallel": spec["max_parallel"],
        "max_repair_rounds": spec["max_repair_rounds"],
        "timeout_seconds": spec["timeout_seconds"],
        "review_policy": spec["review_policy"],
        "allowed_agents": list(spec["allowed_agents"]),
        "allowed_models": list(spec["allowed_models"]),
        "denied_models": list(spec["denied_models"]),
    }


def apply_to_state(state: dict, mode, *, keep_budget_used: bool = True) -> dict:
    """把模式约束落到 state 上；返回变更说明，方便写事件与回显。"""
    key = normalize(mode)
    spec = MODES[key]
    previous = (state.get("v14") or {}).get("mode")

    state.setdefault("config", {})
    state.setdefault("budget", {})
    before = {
        "parallel": state["config"].get("parallel"),
        "timeout_seconds": state["config"].get("timeout_seconds"),
        "launch_budget": state["config"].get("launch_budget"),
        "budget_max": state["budget"].get("max"),
    }

    state["config"]["parallel"] = spec["max_parallel"]
    state["config"]["timeout_seconds"] = spec["timeout_seconds"]
    state["config"]["launch_budget"] = spec["budget"]
    state["budget"]["max"] = spec["budget"]
    if not keep_budget_used:
        state["budget"]["used"] = 0
    state["budget"].setdefault("used", 0)
    state["budget"].setdefault("reserved", 0)

    state["v14"] = {
        "mode": key,
        "label": spec["label"],
        "about": spec["tagline"],
        "limits": limits(key),
        "previous_mode": previous,
        "applied_at": _now(),
        "note": state.get("v14", {}).get("note", "") if isinstance(state.get("v14"), dict) else "",
    }
    changed = {
        "mode": key,
        "previous_mode": previous,
        "before": before,
        "after": {
            "parallel": spec["max_parallel"],
            "timeout_seconds": spec["timeout_seconds"],
            "launch_budget": spec["budget"],
            "budget_max": spec["budget"],
        },
        "limits": state["v14"]["limits"],
    }
    return changed


def state_mode(state: dict) -> str:
    """读取项目当前模式；老项目（V1.3 没有 v14 字段）一律视为 balanced。"""
    v14 = state.get("v14") if isinstance(state.get("v14"), dict) else {}
    return normalize(v14.get("mode"))


def state_limits(state: dict) -> dict:
    v14 = state.get("v14") if isinstance(state.get("v14"), dict) else {}
    current = state_mode(state)
    stored = v14.get("limits") if isinstance(v14.get("limits"), dict) else None
    if stored and normalize(v14.get("mode")) == current:
        merged = dict(limits(current))
        merged.update({k: v for k, v in stored.items() if v is not None})
        return merged
    return limits(current)
