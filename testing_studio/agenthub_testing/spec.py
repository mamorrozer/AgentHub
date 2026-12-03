# -*- coding: utf-8 -*-
"""Project paths and protocol/requirement loading."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from . import util


def studio_root() -> Path:
    return Path(__file__).resolve().parents[1]


PROTOCOL_PATH = studio_root() / "specs" / "snap1_protocol.json"
CASES_PATH = studio_root() / "specs" / "cases_v1.json"
RUNS_DIR = studio_root() / "runs"
TARGETS_PATH = studio_root() / "targets" / "targets.json"
UI_DIR = studio_root() / "ui"


class SpecError(RuntimeError):
    pass


def load_protocol(path: Path = PROTOCOL_PATH) -> Dict[str, Any]:
    doc = util.read_json(path)
    if not isinstance(doc, dict):
        raise SpecError("协议规范不存在或不是 JSON 对象: %s" % path)
    return doc


def requirements(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    items = spec.get("requirements") or []
    return [item for item in items if isinstance(item, dict) and item.get("id")]


def validate_protocol(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Structural checks of the spec itself; does not assert device behaviour."""
    errors: List[str] = []
    frame = spec.get("frame") or {}
    fields = frame.get("fields") or []
    expected = ["sync", "version", "msg_type", "seq", "payload_len", "payload", "crc16"]
    names = [f.get("name") for f in fields]
    if names != expected:
        errors.append("帧字段顺序不符合约定: %s" % names)
    if frame.get("fixed_overhead") != 10:
        errors.append("固定开销应为 10")
    if frame.get("max_payload") != 256:
        errors.append("max_payload 应为 256")
    crc = spec.get("crc") or {}
    if crc.get("algorithm") != "CRC-16/CCITT-FALSE":
        errors.append("CRC 算法应为 CRC-16/CCITT-FALSE")
    if crc.get("poly") != "0x1021" or crc.get("init") != "0xFFFF":
        errors.append("CRC 参数不符合 CCITT-FALSE")
    messages = spec.get("messages") or []
    codes = [m.get("code") for m in messages]
    if sorted(codes) != list(range(1, 8)):
        errors.append("消息码应为 1..7: %s" % codes)
    if len(requirements(spec)) < 10:
        errors.append("需求条目少于 10 条")
    return {
        "schema": "agenthub.testing.spec-validation/1",
        "protocol": spec.get("protocol_id"),
        "ok": not errors,
        "errors": errors,
        "requirement_count": len(requirements(spec)),
        "message_count": len(messages),
    }


def validate_case(case: Dict[str, Any], req_ids: List[str]) -> List[str]:
    errors: List[str] = []
    cid = case.get("case_id") or "<missing>"
    if not case.get("case_id"):
        errors.append("缺少 case_id")
    if case.get("category") not in (
            "normal", "equivalence", "boundary", "invalid", "state", "recovery",
            "byteorder", "length", "crc", "float", "abnormal", "continuous",
            "segmentation", "transport"):
        errors.append("%s: 未知分类 %s" % (cid, case.get("category")))
    if not case.get("requirement_ids"):
        errors.append("%s: 缺少需求追踪" % cid)
    for rid in case.get("requirement_ids") or []:
        if rid not in req_ids:
            errors.append("%s: 未知需求 %s" % (cid, rid))
    if not case.get("steps"):
        errors.append("%s: 没有步骤" % cid)
    for index, step in enumerate(case.get("steps") or []):
        if not step.get("op"):
            errors.append("%s: 第 %d 步缺少 op" % (cid, index + 1))
        if "expect" not in step:
            errors.append("%s: 第 %d 步缺少 expect" % (cid, index + 1))
    return errors
