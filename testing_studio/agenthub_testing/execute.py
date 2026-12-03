# -*- coding: utf-8 -*-
"""Test execution engine: plan, run cases, capture raw I/O, write evidence."""
from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import adapters, codec, ports, util, verify


def _normalize_hex(value: str) -> str:
    return "".join(str(value).split()).upper()


def _float_equal(expected: float, observed: Any) -> bool:
    try:
        observed_f = float(observed)
    except (TypeError, ValueError):
        return False
    return abs(observed_f - expected) <= max(1e-4, abs(expected) * 1e-6)


def _frame_name(frame: Dict[str, Any]) -> str:
    return str(frame.get("msg_name") or "UNKNOWN")


def evaluate_step(step: Dict[str, Any], received: bytes) -> List[Dict[str, Any]]:
    """Compare received bytes with the step expectation; return all failures."""
    failures: List[Dict[str, Any]] = []
    expects = step.get("expect")
    if isinstance(expects, dict):
        expects = [expects]
    expects = expects or []
    frames = codec.split_frames(received)
    step_seq = int(step.get("seq") or 0)
    if len(expects) == 1 and expects[0].get("kind") == "none":
        if frames:
            failures.append({
                "kind": "unexpected_response",
                "detail": "期望静默丢弃/无响应，实际收到 %d 帧" % len(frames),
                "expected": "no response",
                "observed": _frame_name(frames[0]),
            })
        return failures
    if not frames:
        failures.append({
            "kind": "no_response",
            "detail": "期望 %d 帧，实际 0 帧（超时或静默丢弃）" % len(expects),
            "expected": ",".join(_frame_name({"msg_name": codec.MSG_NAMES.get(e.get("msg_type"), "?")})
                                 for e in expects),
            "observed": "timeout",
        })
        return failures
    if len(frames) > len(expects):
        failures.append({
            "kind": "extra_response",
            "detail": "期望 %d 帧，实际 %d 帧" % (len(expects), len(frames)),
            "expected": str(len(expects)),
            "observed": str(len(frames)),
        })
    for index, expect in enumerate(expects):
        if index >= len(frames):
            failures.append({
                "kind": "missing_frame",
                "detail": "第 %d 个期望帧缺失" % (index + 1),
                "expected": str(len(expects)),
                "observed": str(len(frames)),
            })
            continue
        frame = frames[index]
        violations = frame.get("violations") or []
        if expect.get("crc_valid", True) is True and frame.get("crc_valid") is not True:
            failures.append({
                "kind": "crc_invalid",
                "detail": "响应 CRC 校验失败（spec 覆盖 version..payload）",
                "expected": "crc_valid=True",
                "observed": "crc_valid=%s violations=%s" % (frame.get("crc_valid"), violations),
            })
        if expect.get("length_consistent", True) is True \
                and frame.get("length_consistent") is not True:
            failures.append({
                "kind": "length_mismatch",
                "detail": "payload_len 与帧实际长度不一致",
                "expected": "declared=actual",
                "observed": "declared=%s actual=%s" % (
                    frame.get("declared_len"),
                    (frame.get("length") or 0) - codec.OVERHEAD
                    if frame.get("length_consistent") is not None else "n/a"),
            })
        expected_type = expect.get("msg_type")
        if expected_type is not None and frame.get("msg_type") != expected_type:
            failures.append({
                "kind": "msg_type_mismatch",
                "detail": "响应类型错误：期望 %s，实际 %s" % (
                    codec.MSG_NAMES.get(expected_type, expected_type),
                    _frame_name(frame)),
                "expected": codec.MSG_NAMES.get(expected_type, str(expected_type)),
                "observed": _frame_name(frame),
            })
        expected_seq = expect.get("seq", step_seq)
        if expected_seq is not None and frame.get("seq") != expected_seq:
            failures.append({
                "kind": "seq_mismatch",
                "detail": "响应 seq 未回显请求 seq",
                "expected": str(expected_seq),
                "observed": str(frame.get("seq")),
            })
        payload_hex = expect.get("payload_hex")
        if payload_hex:
            observed_hex = _normalize_hex((frame.get("payload") or {}).get("raw_hex", ""))
            if observed_hex != _normalize_hex(payload_hex):
                failures.append({
                    "kind": "payload_mismatch",
                    "detail": "响应 payload 字节与期望不一致",
                    "expected": _normalize_hex(payload_hex),
                    "observed": observed_hex,
                })
        for field, expected in (expect.get("fields") or {}).items():
            observed = (frame.get("payload") or {}).get(field)
            if isinstance(expected, float):
                ok = _float_equal(expected, observed)
            else:
                ok = observed == expected
            if not ok:
                failures.append({
                    "kind": "field_mismatch",
                    "detail": "字段 %s 不符" % field,
                    "field": field,
                    "expected": expected,
                    "observed": observed,
                })
    return failures


def _send_step(session: ports.Session, step: Dict[str, Any]) -> None:
    if step.get("op") == "raw":
        frame = codec.build_request("raw", step.get("params"), 0)
    else:
        frame = codec.build_request(step.get("op"), step.get("params"), int(step.get("seq") or 0))
    split = step.get("split")
    if split:
        offset = 0
        for size in split:
            chunk = frame[offset:offset + int(size)]
            if chunk:
                session.send(chunk)
                offset += int(size)
                time.sleep(0.005)
        if offset < len(frame):
            session.send(frame[offset:])
    elif frame:
        session.send(frame)


def execute_case(runtime: ports.TargetRuntime, case: Dict[str, Any],
                 run_dir: Path, root: Path) -> Dict[str, Any]:
    cid = case["case_id"]
    started = time.time()
    status = "PASS"
    blocked_reason = ""
    steps_out: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    session: Optional[ports.Session] = None
    try:
        session = runtime.session(case.get("channel") or "loopback")
    except ports.TransportBlocked as exc:
        status = "BLOCKED"
        blocked_reason = str(exc)
    except Exception as exc:  # noqa: BLE001
        status = "ERROR"
        blocked_reason = "%s: %s" % (type(exc).__name__, exc)
    if session is not None:
        try:
            for index, step in enumerate(case.get("steps") or []):
                entry: Dict[str, Any] = {
                    "index": index + 1, "op": step.get("op"),
                    "seq": step.get("seq"), "timeout_ms": step.get("timeout_ms"),
                    "note": step.get("note", ""),
                }
                t0 = time.time()
                if step.get("op") == "sleep":
                    ms = int(step.get("ms") or 0)
                    time.sleep(ms / 1000.0)
                    entry.update({"sent_hex": "", "received_hex": "", "frames": [],
                                  "failures": [], "duration_ms": ms})
                    steps_out.append(entry)
                    continue
                sent = codec.build_request(step.get("op"), step.get("params"), int(step.get("seq") or 0))
                _send_step(session, step)
                entry["sent_hex"] = codec.frame_hex(sent)
                received = session.recv(float(step.get("timeout_ms") or 200) / 1000.0)
                entry["received_hex"] = codec.frame_hex(received)
                frames = codec.split_frames(received)
                entry["frames"] = [{
                    "msg_name": f.get("msg_name"), "msg_type": f.get("msg_type"),
                    "seq": f.get("seq"), "declared_len": f.get("declared_len"),
                    "crc_valid": f.get("crc_valid"),
                    "length_consistent": f.get("length_consistent"),
                    "violations": f.get("violations"),
                    "payload": f.get("payload"),
                } for f in frames[:20]]
                step_failures = evaluate_step(step, received)
                entry["failures"] = step_failures
                entry["duration_ms"] = int((time.time() - t0) * 1000)
                steps_out.append(entry)
                if step_failures:
                    failures = step_failures
                    status = "FAIL"
                    break
        except ports.TransportBlocked as exc:
            status = "BLOCKED"
            blocked_reason = str(exc)
        except Exception as exc:  # noqa: BLE001
            status = "ERROR"
            blocked_reason = "%s: %s" % (type(exc).__name__, exc)
        finally:
            session.close()

    if status == "PASS" and not steps_out:
        status = "ERROR"
        blocked_reason = "用例没有可执行步骤"
    result = {
        "case_id": cid, "title": case.get("title"), "category": case.get("category"),
        "requirement_ids": case.get("requirement_ids") or [],
        "channel": case.get("channel") or "loopback", "status": status,
        "severity_if_fail": case.get("severity_if_fail"),
        "blocked_reason": blocked_reason,
        "duration_ms": int((time.time() - started) * 1000),
        "steps": steps_out,
        "failures": failures,
        "failure_signature": "%s:%s" % (
            failures[0].get("kind"),
            failures[0].get("field") or failures[0].get("expected") or failures[0].get("detail")
        ) if failures else "",
        "evidence": {
            "transcript": util.rel(root, run_dir / "cases" / ("%s.json" % cid)),
            "raw": util.rel(root, run_dir / "raw" / ("%s.jsonl" % cid)),
        },
    }
    case_path = run_dir / "cases" / ("%s.json" % cid)
    util.write_json(case_path, result)
    raw_path = run_dir / "raw" / ("%s.jsonl" % cid)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    with raw_path.open("w", encoding="utf-8", newline="\n") as handle:
        for step in steps_out:
            handle.write(json.dumps({"case_id": cid, "step": step["index"],
                                     "sent_hex": step.get("sent_hex"),
                                     "received_hex": step.get("received_hex"),
                                     "failures": step.get("failures")},
                                    ensure_ascii=False) + "\n")
    result["evidence"]["transcript_sha256"] = util.sha256_file(case_path)
    result["evidence"]["raw_sha256"] = util.sha256_file(raw_path)
    util.write_json(case_path, result)
    return result


def _counts(results: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {"total": len(results), "pass": 0, "fail": 0, "blocked": 0, "error": 0}
    for item in results:
        key = str(item.get("status") or "").lower()
        if key in counts:
            counts[key] += 1
    return counts


def _by(results: List[Dict[str, Any]], key: str) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    for item in results:
        group = str(item.get(key) or "unknown")
        bucket = out.setdefault(group, {"total": 0, "pass": 0, "fail": 0, "blocked": 0, "error": 0})
        bucket["total"] += 1
        status = str(item.get("status") or "").lower()
        if status in bucket:
            bucket[status] += 1
    return out


def run_suite(target_id: str, cases: List[Dict[str, Any]], label: Optional[str] = None,
              channels: Optional[List[str]] = None, tool_checks: bool = True,
              root: Optional[Path] = None, timeout_budget_s: int = 300) -> Dict[str, Any]:
    root = Path(root or Path(__file__).resolve().parents[1])
    selected = [c for c in cases if channels is None or c.get("channel") in channels]
    label = label or target_id
    safe = "".join(ch for ch in label if ch.isalnum() or ch in "-_")[:40] or "run"
    run_id = "%s_%s_%s" % (safe, util.stamp(), secrets.token_hex(2))
    run_dir = util.runs_dir(root) / run_id
    (run_dir / "cases").mkdir(parents=True, exist_ok=True)
    (run_dir / "raw").mkdir(parents=True, exist_ok=True)
    started_at = util.now_iso()
    t0 = time.time()
    plan = {
        "schema": "agenthub.testing.plan/1", "run_id": run_id, "target": target_id,
        "protocol": "SNAP-1", "label": label,
        "policy": {
            "blackbox": True, "oracle": "public-spec-only", "network": "loopback-only",
            "hardware": False, "online_model_calls": False, "shell": False,
            "timeout_budget_s": timeout_budget_s,
        },
        "channels": channels or sorted({c.get("channel") for c in selected}),
        "case_ids": [c["case_id"] for c in selected],
        "cases": selected,
        "tool_checks_enabled": tool_checks,
    }
    util.write_json(run_dir / "plan.json", plan)

    need_tcp = any(c.get("channel") == "tcp" for c in selected)
    need_udp = any(c.get("channel") == "udp" for c in selected)
    runtime = ports.TargetRuntime(target_id)
    results: List[Dict[str, Any]] = []
    fatal = ""
    try:
        runtime.start(need_tcp=need_tcp, need_udp=need_udp)
    except Exception as exc:  # noqa: BLE001
        fatal = "%s: %s" % (type(exc).__name__, exc)
    log_lines = ["# run %s target=%s cases=%d" % (run_id, target_id, len(selected))]
    if fatal:
        for case in selected:
            results.append({
                "case_id": case["case_id"], "title": case.get("title"),
                "category": case.get("category"), "requirement_ids": case.get("requirement_ids"),
                "channel": case.get("channel"), "status": "ERROR",
                "severity_if_fail": case.get("severity_if_fail"),
                "blocked_reason": "传输初始化失败: %s" % fatal,
                "duration_ms": 0, "steps": [], "failures": [],
                "failure_signature": "",
                "evidence": {"transcript": "", "raw": ""},
            })
    else:
        for index, case in enumerate(selected):
            if time.time() - t0 > timeout_budget_s:
                results.append({
                    "case_id": case["case_id"], "title": case.get("title"),
                    "category": case.get("category"),
                    "requirement_ids": case.get("requirement_ids"),
                    "channel": case.get("channel"), "status": "ERROR",
                    "severity_if_fail": case.get("severity_if_fail"),
                    "blocked_reason": "超过整轮时间预算 %ss" % timeout_budget_s,
                    "duration_ms": 0, "steps": [], "failures": [],
                    "failure_signature": "", "evidence": {"transcript": "", "raw": ""},
                })
                continue
            result = execute_case(runtime, case, run_dir, root)
            results.append(result)
            log_lines.append("%-4d %-10s %-12s %s" % (
                index + 1, result["status"], result["case_id"], result["title"]))
            print("[%d/%d] %-10s %s" % (index + 1, len(selected), result["status"],
                                        result["case_id"]), flush=True)
    runtime.stop()

    checks: List[Dict[str, Any]] = []
    if tool_checks:
        checks = adapters.run_tool_checks(root)
        for check in checks:
            log_lines.append("tool %-20s %-8s %s" % (check.get("check_id"), check.get("status"),
                                                     check.get("reason", "")))

    finished_at = util.now_iso()
    counts = _counts(results)
    summary: Dict[str, Any] = {
        "schema": "agenthub.testing.run/1",
        "run_id": run_id, "target": target_id, "label": label,
        "started_at": started_at, "finished_at": finished_at,
        "duration_ms": int((time.time() - t0) * 1000),
        "plan": util.rel(root, run_dir / "plan.json"),
        "counts": counts,
        "by_category": _by(results, "category"),
        "by_channel": _by(results, "channel"),
        "tool_checks": checks,
        "results": results,
        "policy": plan["policy"],
        "limitations": [
            "全部靶标为自建合成程序，不代表任何真实设备或赛事题目。",
            "TCP/UDP 仅绑定 127.0.0.1；未连接硬件，未调用在线模型。",
            "BLOCKED 项目保持阻断，不绕过操作系统权限。",
        ],
    }
    summary["tri_state"] = verify.tri_state(summary, selected)
    util.write_json(run_dir / "summary.json", summary)
    (run_dir / "run.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8",
                                     newline="\n")
    util.write_json(util.runs_dir(root) / "latest.json", {
        "run_id": run_id, "target": target_id, "label": label,
        "generated_at": finished_at, "summary": util.rel(root, run_dir / "summary.json"),
    })
    return summary
