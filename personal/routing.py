"""Task-type routing recommendations for the AgentHub personal mainline.

This is *not* a second scheduler.  It only recommends which existing agent
(local / doubao / antigravity) and which existing routing profile should run a
step.  Execution, budget and state stay in ``personal/core.py``.

Policy:
* simple implementation -> native Antigravity + Gemini Hydrogen
* complex implementation -> native Antigravity + Gemini Neon
* code review -> Antigravity ``independent_review`` (Claude Sonnet when available)
* bulk test authoring / document work -> Doubao (low-cost model)
* deterministic test run / file validation / statistics / report -> local
* Opus / XHigh are opt-in only; automatic routing never selects them
* missing price/quota data is reported as UNKNOWN, never invented
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

_MODEL_LOCK = threading.RLock()
_MODEL_CACHE: dict[str, Any] = {"fingerprint": None, "models": []}
_DEFAULT_AGY = str(Path(__file__).resolve().parents[1] / "tools" / "agy" / "bin" / "agy.exe")
os.environ.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")


def _agy_path() -> str:
    env = os.environ.get("ANTIGRAVITY_CLI_PATH", "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    root = Path(__file__).resolve().parent.parent
    discovered = root / "runtime" / "antigravity_cli.json"
    try:
        doc = json.loads(discovered.read_text(encoding="utf-8-sig"))
        path = str((doc.get("discovery") or {}).get("path") or "").strip()
        if path and Path(path).is_file():
            return path
    except (OSError, ValueError):
        pass
    bundled = root / "tools" / "agy" / "bin" / "agy.exe"
    if bundled.is_file():
        return str(bundled)
    return _DEFAULT_AGY if Path(_DEFAULT_AGY).is_file() else ""


def available_models(refresh: bool = False) -> dict[str, Any]:
    """Read the real model list from native agy; never invent model IDs."""
    path = _agy_path()
    if not path:
        return {"status": "CLI_NOT_FOUND", "models": [], "source": "UNKNOWN"}
    from .clients.registry import _configured_agy_pin
    pin = _configured_agy_pin()
    try:
        actual = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        actual = ""
    if len(pin) != 64 or actual != pin:
        return {"status": "AGY_CLI_SHA_MISMATCH", "models": [], "source": "UNKNOWN"}
    mtime = (path, actual)
    with _MODEL_LOCK:
        if not refresh and _MODEL_CACHE["models"] and _MODEL_CACHE["fingerprint"] == mtime:
            return {"status": "CACHED", "models": list(_MODEL_CACHE["models"]),
                    "source": "agy models", "cli": path, "sha_mtime": mtime}
        try:
            proc = subprocess.run([path, "models"], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"status": "PROBE_FAILED", "models": [], "source": "UNKNOWN",
                    "error": str(exc), "cli": path}
    models = []
    for line in (proc.stdout or "").splitlines():
        token = line.strip().split("\t")[0].strip()
        if token.startswith("gemini-") or token.startswith("claude-"):
            models.append(token)
    with _MODEL_LOCK:
        _MODEL_CACHE.update({"fingerprint": mtime, "models": models})
    return {"status": "OBSERVED" if models else "EMPTY", "models": models,
            "source": "agy models", "cli": path, "sha_mtime": mtime,
            "returncode": proc.returncode}


TASK_KINDS: dict[str, dict[str, Any]] = {
    "simple_implementation": {
        "agent": "antigravity", "routing_profile": "fast_implementation",
        "model": "gemini-4-hydrogen-medium", "cost_tier": "economy",
        "reason": "常规实现/脚手架：低成本 Gemini Hydrogen",
    },
    "complex_implementation": {
        "agent": "antigravity", "routing_profile": "complex_coding",
        "model": "gemini-4-neon-high", "cost_tier": "standard",
        "reason": "复杂实现/多文件重构：Gemini Neon 高推理档",
    },
    "code_review": {
        "agent": "antigravity", "routing_profile": "independent_review",
        "model": "claude-sonnet-5-5-medium", "cost_tier": "standard",
        "fallback_model": "gemini-4-neon-high",
        "reason": "跨模型族代码审查：优先 Claude Sonnet，不可用时回退 Neon",
    },
    "test_authoring": {
        "agent": "doubao", "routing_profile": None,
        "model": None, "cost_tier": "economy",
        "reason": "批量测试生成：豆包低成本执行链；实际模型以运行证据为准",
    },
    "document_work": {
        "agent": "doubao", "routing_profile": None,
        "model": None, "cost_tier": "economy",
        "reason": "文档整理/汇总：豆包低成本执行链；实际模型以运行证据为准",
    },
    "deterministic": {
        "agent": "local", "routing_profile": None,
        "model": None, "cost_tier": "none",
        "reason": "确定性执行：本地 unittest/文件校验/统计/报告",
    },
    "test_repair": {
        "agent": "antigravity", "routing_profile": "testing_and_repair",
        "model": "gemini-4-hydrogen-high", "cost_tier": "economy",
        "reason": "失败修复/回归：Hydrogen High 平衡档",
    },
}

_COMPLEX_MARKERS = (
    "复杂", "架构", "重构", "多文件", "算法", "并发", "性能", "嵌入式", "ai",
    "模型", "协议", "状态机", "跨平台", "安全", "迁移", "refactor", "architecture",
    "multi-file", "concurrent", "performance", "embedded", "protocol",
)
_REVIEW_MARKERS = ("审查", "review", "代码评审", "静态分析", "安全审计")
_DOC_MARKERS = ("文档", "手册", "readme", "整理", "汇总", "报告", "说明")
_TEST_AUTHOR_MARKERS = ("写测试", "生成测试", "测试用例", "batch test", "单元测试生成")


def classify(step: dict[str, Any], goal: str = "") -> str:
    """Return one task kind from the step role/title/goal text."""
    explicit = str(step.get("task_type") or "").strip()
    if explicit in TASK_KINDS:
        return explicit
    role = str(step.get("role") or "").lower()
    text = " ".join([str(step.get("title") or ""), str(step.get("prompt") or ""),
                     str(step.get("custom_prompt") or ""), goal]).lower()
    if role in {"review", "independent_review"} or any(m in text for m in _REVIEW_MARKERS):
        return "code_review"
    if role in {"verify", "validate", "summarize", "statistics", "report", "local"}:
        return "deterministic"
    if role in {"tests", "test_authoring"} and any(m in text for m in _TEST_AUTHOR_MARKERS):
        return "test_authoring"
    if role in {"repair", "fix"}:
        return "test_repair"
    if any(m in text for m in _DOC_MARKERS) and role not in {"implement", "complex_coding"}:
        return "document_work"
    if role in {"implement", "complex_coding", "architect"}:
        if role in {"complex_coding", "architect"} or any(m in text for m in _COMPLEX_MARKERS):
            return "complex_implementation"
        return "simple_implementation"
    return "simple_implementation"


def recommend(step: dict[str, Any], goal: str = "",
              project: Any = None) -> dict[str, Any]:
    """Return an explicit, auditable recommendation; never a hidden dispatch.

    ``project`` is optional so every existing caller keeps working.  When the
    project has opted in to ``agenthub_model_router`` and the package is
    importable, the model-router decision is attached and may override the
    legacy recommendation.  Without the package or the opt-in this function
    behaves exactly as before.
    """
    kind = classify(step, goal)
    spec = dict(TASK_KINDS[kind])
    model = step.get("model")
    availability = "UNKNOWN"
    availability_source = "runtime model discovery not performed"
    if model:
        model = str(model).strip()
        spec["model"] = model
        spec["selection_source"] = "explicit_step_model"
    elif step.get("agent"):
        spec["agent"] = step["agent"]
        spec["selection_source"] = "explicit_step_agent"
    else:
        spec["selection_source"] = "task_type_router"

    if spec.get("agent") == "antigravity" and spec.get("model"):
        info = available_models()
        models = info.get("models") or []
        availability_source = "agy models (%s)" % info.get("status")
        if models:
            if spec["model"] in models:
                availability = "OBSERVED_AVAILABLE"
            elif spec.get("fallback_model") and spec["fallback_model"] in models:
                original = spec["model"]
                spec["model"] = spec["fallback_model"]
                spec["reason"] = "%s；%s 未出现在原生模型列表中，回退 %s" % (
                    spec["reason"], original, spec["model"])
                spec["model_fallback_from"] = original
                availability = "OBSERVED_AVAILABLE"
            else:
                availability = "OBSERVED_UNAVAILABLE"
        else:
            availability = "UNKNOWN"
    if spec.get("model") and "opus" in str(spec["model"]).lower():
        spec["premium_opt_in"] = True
        spec["selection_source"] = "explicit_premium_model"
    result = {
        "schema": "agenthub.personal.routing-recommendation/1",
        "task_kind": kind,
        "agent": spec.get("agent"),
        "model": spec.get("model") or "UNKNOWN",
        "routing_profile": spec.get("routing_profile"),
        "cost_tier": spec.get("cost_tier", "UNKNOWN"),
        "reason": spec.get("reason"),
        "selection_source": spec.get("selection_source"),
        "premium_opt_in": bool(spec.get("premium_opt_in")),
        "model_availability": availability,
        "model_availability_source": availability_source,
        "model_fallback_from": spec.get("model_fallback_from"),
        "paid_overage_allowed": False,
        "quota": "UNKNOWN",
        "price": "UNKNOWN",
        "note": "cost_tier 仅为预设等级，不是真实计费；真实 Token/额度不可得时保持 UNKNOWN",
    }
    if str(result.get("agent") or "").lower() == "local":
        result["model_router"] = {"decision": "BYPASS", "code": "DETERMINISTIC_LOCAL_TASK"}
        return result
    try:
        from agenthub_model_router import integration as _model_router
    except ImportError:
        return result
    try:
        return _model_router.apply_routing_decision(
            result, step, goal, project=project)
    except Exception as exc:  # noqa: BLE001 - an enabled router must fail closed
        if _model_router.is_enabled(project):
            result["routing_blocked"] = True
            result["router_code"] = "MODEL_ROUTER_INTERNAL_ERROR"
            result["model_router"] = {
                "schema": "agenthub.model_router.integration/1",
                "decision": "ERROR", "code": "MODEL_ROUTER_INTERNAL_ERROR",
                "detail": "%s: %s" % (type(exc).__name__, exc),
                "active": True,
            }
        return result


def recommend_kind(kind: str, goal: str = "") -> dict[str, Any]:
    return recommend({"task_type": kind}, goal)


def describe_matrix() -> dict[str, Any]:
    return {
        "schema": "agenthub.personal.routing-matrix/1",
        "task_kinds": TASK_KINDS,
        "models": available_models(),
        "rules": [
            "简单实现优先 Gemini Hydrogen",
            "复杂实现使用 Gemini Neon",
            "代码审查优先 Claude Sonnet，缺席时回退 Gemini Neon",
            "批量测试/文档优先豆包低成本执行链",
            "确定性测试/文件校验/统计/报告优先 Local",
            "Opus/XHigh 仅按需启用，自动路由永不选择",
            "UNKNOWN 不重放，不自动开启付费超额",
        ],
        "quota_note": "模型价格、消耗与实际可用性未知时一律 UNKNOWN",
    }
