# -*- coding: utf-8 -*-
"""Defect registration, delta-debugged minimal reproduction and root-cause hints.

The classifier only uses observed protocol behaviour and case metadata.  It
never reads a defect manifest or an answer key.
"""
from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import execute, ports, util, verify

AREA_INFO: Dict[str, Dict[str, Any]] = {
    "crc": {
        "title": "响应帧 CRC 与规范不一致",
        "root_cause": "CRC 覆盖范围或算法实现与 PROTOCOL_SPEC 第 2 节不符",
        "confidence": 0.85,
        "next_action": "对照规范检查 CRC 是否覆盖 version..payload、是否排除 sync 与 CRC 自身",
    },
    "length": {
        "title": "payload_len 定义与帧实际长度不一致",
        "root_cause": "长度字段可能把 CRC 或帧头计入 payload_len",
        "confidence": 0.85,
        "next_action": "核对 payload_len 是否只统计 payload，且接收端按该长度切片",
    },
    "byteorder": {
        "title": "sample_rate 字节序错误",
        "root_cause": "小端字段被按大端读写，或回读编码与规范不一致",
        "confidence": 0.9,
        "next_action": "检查 SET_CONFIG/GET_CONFIG 的 sample_rate_hz 是否使用 little-endian",
    },
    "float_endian": {
        "title": "浮点字段字节序错误",
        "root_cause": "IEEE-754 binary32 未按大端编码，温度值被错误解释",
        "confidence": 0.9,
        "next_action": "检查 temperature_c / sample 是否按 4 字节大端 f32 编解码",
    },
    "seq": {
        "title": "响应 seq 未回显请求 seq",
        "root_cause": "设备使用独立发送计数器或错误位宽，未复制请求序列号",
        "confidence": 0.9,
        "next_action": "检查响应构造是否直接复用请求 seq",
    },
    "state_guard": {
        "title": "状态机约束缺失",
        "root_cause": "未握手或状态不符时仍返回正常响应，缺少 E_STATE 保护",
        "confidence": 0.85,
        "next_action": "对照状态机表检查每个请求的前置状态与 NACK E_STATE",
    },
    "param_validation": {
        "title": "参数校验缺失或错误",
        "root_cause": "mode/rate/reserved 越界时未返回 NACK E_PARAM",
        "confidence": 0.8,
        "next_action": "检查 SET_CONFIG 的取值范围与 detail 编码",
    },
    "recovery": {
        "title": "异常帧后设备失去响应",
        "root_cause": "CRC/版本/长度异常后进入不可恢复状态，未保持后续帧可处理",
        "confidence": 0.85,
        "next_action": "检查异常帧处理是否只丢弃当前帧并清理缓冲",
    },
    "framing": {
        "title": "连续帧或分段重组失败",
        "root_cause": "接收端按“一次读取=一个帧”处理，未按 payload_len 缓冲重组",
        "confidence": 0.9,
        "next_action": "检查接收循环是否持续取帧、是否保留半帧缓冲",
    },
    "no_response": {
        "title": "合法请求未获得响应",
        "root_cause": "请求被静默丢弃或响应路径缺失",
        "confidence": 0.6,
        "next_action": "复现后检查请求是否被错误归类为异常帧",
    },
    "payload": {
        "title": "响应 payload 与规范字节不一致",
        "root_cause": "字段编码或标志位实现与规范不符",
        "confidence": 0.75,
        "next_action": "逐字段对照规范解码响应 payload",
    },
    "other": {
        "title": "未分类的协议偏差",
        "root_cause": "需要人工复核最小复现与原始字节",
        "confidence": 0.4,
        "next_action": "人工比较期望帧与实际帧",
    },
}


def classify(result: Dict[str, Any]) -> str:
    failures = result.get("failures") or [{}]
    first = failures[0]
    kind = first.get("kind")
    field = first.get("field")
    category = result.get("category")
    if kind == "crc_invalid":
        return "crc"
    if kind == "length_mismatch":
        return "length"
    if kind == "field_mismatch":
        if field == "sample_rate_hz":
            return "byteorder"
        if field in ("temperature_c", "sample"):
            return "float_endian"
        return "payload"
    if kind == "seq_mismatch":
        return "seq"
    if kind == "msg_type_mismatch":
        if first.get("expected") == "NACK":
            if category in ("invalid", "equivalence"):
                return "param_validation"
            return "state_guard"
        return "other"
    if kind in ("no_response", "missing_frame"):
        if category in ("crc", "recovery"):
            return "recovery"
        if category in ("invalid", "abnormal") and len(result.get("steps") or []) >= 2:
            return "recovery"
        if category in ("continuous", "segmentation", "transport", "length"):
            return "framing"
        return "no_response"
    if kind == "unexpected_response":
        return "state_guard"
    if kind == "payload_mismatch":
        return "float_endian" if category == "float" else "payload"
    return "other"


def _severity(results: List[Dict[str, Any]]) -> str:
    order = {"blocker": 3, "major": 2, "minor": 1}
    level = "minor"
    for result in results:
        raw = result.get("severity_if_fail") or "minor"
        mapped = {"critical": "blocker", "major": "major", "minor": "minor"}.get(raw, raw)
        if order.get(mapped, 0) > order.get(level, 0):
            level = mapped
    return level


def _case_runtime(case: Dict[str, Any]) -> ports.TargetRuntime:
    runtime = ports.TargetRuntime(case.get("target") or "")
    return runtime


def _run_subset(target_id: str, case: Dict[str, Any], steps: List[Dict[str, Any]],
                work_dir: Path, root: Path, runtime: Optional[ports.TargetRuntime] = None) -> Dict[str, Any]:
    owns = runtime is None
    if owns:
        needs_tcp = case.get("channel") == "tcp"
        needs_udp = case.get("channel") == "udp"
        runtime = ports.TargetRuntime(target_id)
        runtime.start(need_tcp=needs_tcp, need_udp=needs_udp)
    subset = dict(case)
    subset["steps"] = steps
    try:
        return execute.execute_case(runtime, subset, work_dir, root)
    finally:
        if owns:
            runtime.stop()


def _ddmin(steps: List[Dict[str, Any]],
           test: Callable[[List[Dict[str, Any]]], bool]) -> List[Dict[str, Any]]:
    current = list(steps)
    if len(current) <= 1:
        return current
    n = 2
    while len(current) >= 2:
        chunk = int(math.ceil(len(current) / float(n)))
        reduced = False
        for start in range(0, len(current), chunk):
            subset = current[start:start + chunk]
            if subset and test(subset):
                current = subset
                n = max(2, n - 1)
                reduced = True
                break
        if not reduced:
            if n >= len(current):
                break
            n = min(len(current), n * 2)
    return current


def _expected_summary(result: Dict[str, Any]) -> Dict[str, Any]:
    first = (result.get("failures") or [{}])[0]
    return {"expected": first.get("expected"), "observed": first.get("observed"),
            "kind": first.get("kind"), "field": first.get("field")}


def analyze_run(run_id: str, root: Optional[Path] = None,
                do_repro: bool = True) -> Dict[str, Any]:
    root = Path(root or Path(__file__).resolve().parents[1])
    run_dir = util.runs_dir(root) / run_id
    summary = util.read_json(run_dir / "summary.json")
    if not summary:
        raise FileNotFoundError("运行不存在: %s" % run_id)
    plan = util.read_json(run_dir / "plan.json") or {}
    cases = {c["case_id"]: c for c in plan.get("cases") or []}
    results = summary.get("results") or []
    failing = [r for r in results if r.get("status") == "FAIL"]
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for result in failing:
        groups.setdefault(classify(result), []).append(result)

    defects: List[Dict[str, Any]] = []
    index = 0
    for area, group in sorted(groups.items()):
        index += 1
        defect_id = "DEF-%03d" % index
        primary = group[0]
        case = cases.get(primary["case_id"])
        info = AREA_INFO.get(area, AREA_INFO["other"])
        case_ids = [r["case_id"] for r in group]
        defect_dir = run_dir / "repro" / defect_id
        defect_dir.mkdir(parents=True, exist_ok=True)
        minimal = None
        stability = {"runs": 0, "reproduced": 0}
        if do_repro and case:
            steps = case.get("steps") or []

            def predicate(subset: List[Dict[str, Any]]) -> bool:
                if not subset:
                    return False
                trial = _run_subset(summary["target"], case, subset, defect_dir, root)
                return trial.get("status") == "FAIL" and classify(trial) == area

            # Fast path: a single step may already reproduce.
            chosen = None
            for step in steps:
                if predicate([step]):
                    chosen = [step]
                    break
            if chosen is None:
                chosen = _ddmin(steps, predicate)
            final = None
            for attempt in range(3):
                final = _run_subset(summary["target"], case, chosen, defect_dir, root)
                stability["runs"] += 1
                if final.get("status") == "FAIL" and classify(final) == area:
                    stability["reproduced"] += 1
            case_out = {
                "case_id": case["case_id"], "target": summary["target"],
                "title": case.get("title"), "category": case.get("category"),
                "requirement_ids": case.get("requirement_ids"),
                "channel": case.get("channel"),
                "steps": chosen, "expected": _expected_summary(primary),
                "stability": stability, "area": area,
            }
            util.write_json(defect_dir / "minimal_case.json", case_out)
            request_hex = []
            for step in chosen:
                try:
                    request_hex.append(codec_hex(step))
                except Exception:  # noqa: BLE001
                    request_hex.append("")
            minimal = {
                "steps": chosen, "step_count": len(chosen),
                "request_hex": request_hex,
                "case_file": util.rel(root, defect_dir / "minimal_case.json"),
                "replay_command": "python -m agenthub_testing.cli replay --run %s --defect %s"
                                  % (run_id, defect_id),
            }
            if final is not None:
                final_path = run_dir / "repro" / defect_id / "cases" / ("%s.json" % case["case_id"])
                if final_path.is_file():
                    shutil.copyfile(final_path, defect_dir / "repro_result.json")
        confirmed = stability["reproduced"] == 3
        defect = {
            "defect_id": defect_id,
            "run_id": run_id,
            "target": summary["target"],
            "area": area,
            "title": info["title"],
            "severity": _severity(group),
            "status": "CONFIRMED" if confirmed else ("TENTATIVE" if do_repro else "OPEN"),
            "case_ids": case_ids,
            "cases": [{"case_id": r["case_id"], "title": r.get("title"),
                       "category": r.get("category"), "channel": r.get("channel")}
                      for r in group],
            "expected": _expected_summary(primary),
            "root_cause": {
                "hypothesis": info["root_cause"], "confidence": info["confidence"],
                "basis": "仅依据协议行为、期望值与实际值；需人工确认",
                "next_action": info["next_action"],
            },
            "minimal_repro": minimal,
            "reproducibility": stability,
            "evidence": {
                "transcripts": [r.get("evidence", {}).get("transcript") for r in group],
                "primary_raw": primary.get("evidence", {}).get("raw"),
                "minimal_case": minimal.get("case_file") if minimal else None,
            },
            "first_observed": {
                "case_id": primary["case_id"],
                "failure": (primary.get("failures") or [{}])[0],
                "received_hex": (primary.get("steps") or [{}])[-1].get("received_hex"),
            },
        }
        util.write_json(defect_dir / "defect.json", defect)
        defects.append(defect)

    stats = {
        "schema": "agenthub.testing.defect-stats/1", "run_id": run_id,
        "target": summary["target"], "total": len(defects),
        "by_severity": _bucket(defects, "severity"),
        "by_area": _bucket(defects, "area"),
        "confirmed": len([d for d in defects if d["status"] == "CONFIRMED"]),
        "tentative": len([d for d in defects if d["status"] == "TENTATIVE"]),
    }
    util.write_json(run_dir / "defects.json", {
        "schema": "agenthub.testing.defects/1", "run_id": run_id,
        "target": summary["target"], "defect_count": len(defects),
        "defects": defects,
        "note": "缺陷来自真实失败用例；最小复现由 ddmin 在步骤级收缩，并以 3 次重放验证稳定性。",
    })
    util.write_json(run_dir / "defect_stats.json", stats)
    summary["defects"] = [d["defect_id"] for d in defects]
    summary["defect_count"] = len(defects)
    summary["tri_state"] = verify.finalize_discovery(summary, defects)
    util.write_json(run_dir / "summary.json", summary)
    return {"run_id": run_id, "defects": defects, "stats": stats, "summary": summary}


def _bucket(items: List[Dict[str, Any]], key: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for item in items:
        value = str(item.get(key) or "unknown")
        out[value] = out.get(value, 0) + 1
    return out


def codec_hex(step: Dict[str, Any]) -> str:
    from . import codec
    frame = codec.build_request(step.get("op"), step.get("params"), int(step.get("seq") or 0))
    return codec.frame_hex(frame)


def replay(run_id: str, defect_id: str, root: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(root or Path(__file__).resolve().parents[1])
    run_dir = util.runs_dir(root) / run_id
    defect = util.read_json(run_dir / "repro" / defect_id / "defect.json")
    case = util.read_json(run_dir / "repro" / defect_id / "minimal_case.json")
    if not defect or not case:
        raise FileNotFoundError("缺陷或最小复现不存在: %s/%s" % (run_id, defect_id))
    work = run_dir / "repro" / defect_id / "replay"
    result = _run_subset(defect["target"], case, case["steps"], work, root)
    print(util.rel(root, work / "cases" / ("%s.json" % case["case_id"])))
    return {"status": result.get("status"), "signature": result.get("failure_signature"),
            "failures": result.get("failures"), "matches_area": classify(result) == defect["area"]}
