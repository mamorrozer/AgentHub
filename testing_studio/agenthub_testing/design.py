# -*- coding: utf-8 -*-
"""Spec-driven test design.

Every case is derived from the public SNAP-1 spec and the requirement list.
No target behaviour, defect list or answer key is imported here.
"""
from __future__ import annotations

import struct
from typing import Any, Dict, List, Optional

from . import codec
from . import spec as specmod

STATUS_READY = {
    "state": 1, "state_name": "READY", "flags": 0,
    "temperature_c": 25.5, "voltage_mv": 3300, "error_code": 0,
}
STATUS_STREAM = {
    "state": 2, "state_name": "STREAMING", "flags": 1,
    "temperature_c": 25.5, "voltage_mv": 3300, "error_code": 0,
}


def _ack(**fields) -> Dict[str, Any]:
    return {"kind": "frame", "msg_type": codec.ACK, "fields": fields}


def _status(**over) -> Dict[str, Any]:
    body = dict(STATUS_READY)
    body.update(over)
    return {"kind": "frame", "msg_type": codec.GET_STATUS, "fields": body}


def _config(mode: int, rate: int, reserved: int = 0) -> Dict[str, Any]:
    return {"kind": "frame", "msg_type": codec.GET_CONFIG,
            "fields": {"mode": mode, "sample_rate_hz": rate, "reserved": reserved}}


def _status_stream(temperature: float = 25.5) -> Dict[str, Any]:
    body = dict(STATUS_STREAM)
    body["temperature_c"] = temperature
    return {"kind": "frame", "msg_type": codec.GET_STATUS, "fields": body}


def _nack(code: int, detail: Optional[int] = None) -> Dict[str, Any]:
    fields: Dict[str, Any] = {"code": code, "code_name": codec.ERROR_NAMES[code]}
    if detail is not None:
        fields["detail"] = detail
    return {"kind": "frame", "msg_type": codec.NACK, "fields": fields}


NONE = {"kind": "none"}


def _step(op: str, expect: Dict[str, Any] | List[Dict[str, Any]], seq: int = 1,
          params: Optional[Dict[str, Any]] = None, timeout_ms: int = 200,
          split: Optional[List[int]] = None, note: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "op": op, "params": params or {}, "seq": seq, "timeout_ms": timeout_ms,
        "expect": expect,
    }
    if split:
        out["split"] = split
    if note:
        out["note"] = note
    return out


def _sleep(ms: int, note: str = "") -> Dict[str, Any]:
    return {"op": "sleep", "ms": ms, "params": {}, "seq": 0,
            "timeout_ms": 0, "expect": NONE, "note": note}


def _with_seq(expect: Dict[str, Any], seq: int) -> Dict[str, Any]:
    out = dict(expect)
    out["seq"] = seq
    return out


def _case(cid: str, title: str, category: str, reqs: List[str],
          steps: List[Dict[str, Any]], severity: str = "major",
          channel: str = "loopback", precondition: str = "") -> Dict[str, Any]:
    return {
        "case_id": cid, "title": title, "category": category,
        "requirement_ids": reqs, "channel": channel, "severity_if_fail": severity,
        "precondition": precondition, "steps": steps, "oracle": "public-spec-only",
    }


def _hex(frame: bytes) -> str:
    return codec.frame_hex(frame)


def _raw(msg_type: int, seq: int, payload: bytes) -> Dict[str, Any]:
    return {"hex": _hex(codec.encode_frame(msg_type, seq, payload))}


def build_cases(spec: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    req_ids = [r["id"] for r in specmod.requirements(spec or specmod.load_protocol())]
    cases: List[Dict[str, Any]] = []

    # ---------------- normal ----------------
    cases += [
        _case("TC-N-001", "HELLO 正常握手并回显 device_id", "normal", ["REQ-007"],
              [_step("hello", _ack(echo_device_id=0x1234, fw_version=0x0102, max_payload=256),
                     seq=1, params={"device_id": 0x1234})], "critical"),
        _case("TC-N-002", "HELLO device_id=0 与 seq=65535 边界", "boundary", ["REQ-006", "REQ-007"],
              [_step("hello", _ack(echo_device_id=0, fw_version=0x0102, max_payload=256),
                     seq=0xFFFF, params={"device_id": 0})], "major"),
        _case("TC-N-003", "握手后 GET_STATUS 返回 READY", "normal", ["REQ-008"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("get_status", _status(), seq=2)], "critical"),
        _case("TC-N-004", "握手后 GET_CONFIG 默认 100Hz", "normal", ["REQ-009"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("get_config", _config(0, 100), seq=2)], "major"),
        _case("TC-N-005", "SET_CONFIG mode=1 进入 STREAMING", "normal", ["REQ-009", "REQ-010"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("get_status", _status(**STATUS_STREAM), seq=3)], "critical"),
        _case("TC-N-006", "配置写入后回读一致", "normal", ["REQ-009"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 250}),
               _step("get_config", _config(1, 250), seq=3)], "major"),
        _case("TC-N-007", "STREAM 后状态温度更新且保持流式", "normal", ["REQ-008", "REQ-009"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("stream", _ack(), seq=3, params={"sample": 12.75}),
               _step("get_status", _status_stream(12.75), seq=4)],
              "major"),
        _case("TC-N-008", "mode=0 返回 READY", "normal", ["REQ-009", "REQ-010"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("set_config", _ack(), seq=3, params={"mode": 0, "sample_rate_hz": 100}),
               _step("get_status", _status(), seq=4)], "major"),
        _case("TC-N-009", "STREAMING 下重复配置保持流式状态", "normal", ["REQ-009", "REQ-018"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 250}),
               _step("set_config", _ack(), seq=3, params={"mode": 1, "sample_rate_hz": 750}),
               _step("get_config", _config(1, 750), seq=4),
               _step("get_status", _status(**STATUS_STREAM), seq=5)], "major"),
        _case("TC-N-010", "STREAM sample=0.0 正常", "boundary", ["REQ-005", "REQ-008"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("stream", _ack(), seq=3, params={"sample": 0.0}),
               _step("get_status", _status_stream(0.0), seq=4)],
              "major"),
    ]

    # ---------------- equivalence ----------------
    cases += [
        _case("TC-EQ-001", "等价类：rate=1 合法", "equivalence", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 1}),
               _step("get_config", _config(1, 1), seq=3)], "major"),
        _case("TC-EQ-002", "等价类：rate=10 合法", "equivalence", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 10}),
               _step("get_config", _config(1, 10), seq=3)], "major"),
        _case("TC-EQ-003", "等价类：rate=500 合法", "equivalence", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 500}),
               _step("get_config", _config(1, 500), seq=3)], "major"),
        _case("TC-EQ-004", "等价类：rate=1000 合法上边界", "equivalence", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 1000}),
               _step("get_config", _config(1, 1000), seq=3)], "major"),
        _case("TC-EQ-005", "等价类：mode=0 合法", "equivalence", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 0, "sample_rate_hz": 100},
                     )], "major"),
        _case("TC-EQ-006", "等价类：mode=1 合法", "equivalence", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100})],
              "major"),
        _case("TC-EQ-007", "非法类：rate=0", "invalid", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _nack(codec.E_PARAM, 2), seq=2,
                     params={"mode": 1, "sample_rate_hz": 0})], "critical"),
        _case("TC-EQ-008", "非法类：rate=1001 上边界外", "invalid", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _nack(codec.E_PARAM, 2), seq=2,
                     params={"mode": 1, "sample_rate_hz": 1001})], "critical"),
        _case("TC-EQ-009", "非法类：rate=65535", "invalid", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _nack(codec.E_PARAM, 2), seq=2,
                     params={"mode": 1, "sample_rate_hz": 65535})], "critical"),
        _case("TC-EQ-010", "非法类：mode=2", "invalid", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _nack(codec.E_PARAM, 1), seq=2,
                     params={"mode": 2, "sample_rate_hz": 100})], "critical"),
        _case("TC-EQ-011", "非法类：reserved=1", "invalid", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _nack(codec.E_PARAM, 3), seq=2,
                     params={"mode": 1, "sample_rate_hz": 100, "reserved": 1})], "major"),
    ]

    # ---------------- length / boundary ----------------
    cases += [
        _case("TC-B-001", "边界：payload_len=256 被接受并按长度解析", "boundary", ["REQ-002", "REQ-017"],
              [_step("raw", _nack(codec.E_TYPE, 0x42), seq=7,
                     params=_raw(0x42, 7, b"\x00" * 256), timeout_ms=200)], "major"),
        _case("TC-B-002", "边界：payload_len=257 超长帧被丢弃", "boundary", ["REQ-017"],
              [_step("raw", NONE, seq=8,
                     params={"hex": _hex(struct.pack(">HBBHH", codec.SYNC, 1, codec.GET_STATUS, 8, 257)
                                         + b"\x00" * 4)}, timeout_ms=200),
               _sleep(300, "等待接收端丢弃不完整超长帧"),
               _step("hello", _ack(echo_device_id=0x1234), seq=9, params={"device_id": 0x1234})],
              "major"),
        _case("TC-L-001", "长度字段与声明一致（正常帧）", "length", ["REQ-002"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234})],
              "major"),
        _case("TC-L-002", "长度字段：截断帧后超时并恢复", "length", ["REQ-002", "REQ-013"],
              [_step("raw", NONE, seq=2, params={"hex": _hex(codec.build_hello(0x1234, 2)[:-2])},
                     timeout_ms=150),
               _sleep(350, "等待接收端缓冲超时"),
               _step("hello", _ack(echo_device_id=0x1234), seq=3, params={"device_id": 0x1234})],
              "major"),
        _case("TC-L-003", "长度字段：声明 0 但携带多余字节", "length", ["REQ-002"],
              [_step("raw", NONE, seq=4,
                     params={"hex": _hex(struct.pack(">HBBHH", codec.SYNC, 1, codec.HELLO, 4, 0)
                                         + b"\x00" * 6 + struct.pack(">H", 0x1234))},
                     timeout_ms=150)], "minor"),
    ]

    # ---------------- invalid / CRC / abnormal ----------------
    cases += [
        _case("TC-IV-001", "非法：未知 msg_type=0x42", "invalid", ["REQ-012"],
              [_step("raw", _nack(codec.E_TYPE, 0x42), seq=1, params=_raw(0x42, 1, b""))],
              "critical"),
        _case("TC-IV-002", "非法：version=2 帧被丢弃", "invalid", ["REQ-001"],
              [_step("raw", NONE, seq=2,
                     params={"hex": _hex(codec.encode_frame(codec.HELLO, 2, b"\x00\x00\x00\x01", version=2))},
                     timeout_ms=150),
               _step("hello", _ack(echo_device_id=0x1234), seq=3, params={"device_id": 0x1234})],
              "major"),
        _case("TC-IV-003", "非法：sync 错误帧被丢弃", "invalid", ["REQ-001"],
              [_step("raw", NONE, seq=3,
                     params={"hex": _hex(codec.encode_frame(codec.GET_STATUS, 3, b"", sync=0x0000))},
                     timeout_ms=150),
               _step("hello", _ack(echo_device_id=0x1234), seq=4, params={"device_id": 0x1234})],
              "major"),
        _case("TC-IV-004", "非法：SET_CONFIG payload 只有 3 字节", "invalid", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("raw", _nack(codec.E_LEN, 3), seq=2,
                     params=_raw(codec.SET_CONFIG, 2, b"\x01\x64\x00"))], "major"),
        _case("TC-IV-005", "非法：mode=255", "invalid", ["REQ-011"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _nack(codec.E_PARAM, 1), seq=2,
                     params={"mode": 255, "sample_rate_hz": 100})], "critical"),
        _case("TC-CRC-001", "CRC：payload 位翻转被丢弃", "crc", ["REQ-003"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("raw", NONE, seq=2, params={"hex": _corrupt(codec.build_get_status(2), 8)},
                     timeout_ms=150),
               _step("get_status", _status(), seq=3)], "critical"),
        _case("TC-CRC-002", "CRC：CRC 自身位翻转被丢弃", "crc", ["REQ-003"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("raw", NONE, seq=2, params={"hex": _corrupt(codec.build_get_status(2), 9)},
                     timeout_ms=150),
               _step("get_status", _status(), seq=3)], "critical"),
        _case("TC-CRC-003", "CRC：seq 头部位翻转导致校验失败", "crc", ["REQ-003", "REQ-004"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("raw", NONE, seq=2, params={"hex": _corrupt(codec.build_get_status(2), 5)},
                     timeout_ms=150),
               _step("get_status", _status(), seq=3)], "critical"),
        _case("TC-CRC-004", "CRC：正常帧响应校验通过", "crc", ["REQ-003"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234})],
              "major"),
        _case("TC-AB-001", "异常：空字节流不产生响应", "abnormal", ["REQ-016"],
              [_step("raw", NONE, seq=1, params={"hex": ""}, timeout_ms=150)], "minor"),
        _case("TC-AB-002", "异常：只有 sync 两个字节", "abnormal", ["REQ-001", "REQ-016"],
              [_step("raw", NONE, seq=2, params={"hex": "A5 5A"}, timeout_ms=150),
               _sleep(300, "等待接收端缓冲超时"),
               _step("hello", _ack(echo_device_id=0x1234), seq=3, params={"device_id": 0x1234})],
              "major"),
        _case("TC-AB-003", "异常：随机 8 字节垃圾", "abnormal", ["REQ-001"],
              [_step("raw", NONE, seq=3, params={"hex": "00 11 22 33 44 55 66 77"}, timeout_ms=150),
               _step("hello", _ack(echo_device_id=0x1234), seq=4, params={"device_id": 0x1234})],
              "major"),
        _case("TC-AB-004", "异常：version=0 帧", "abnormal", ["REQ-001"],
              [_step("raw", NONE, seq=4,
                     params={"hex": _hex(codec.encode_frame(codec.GET_STATUS, 4, b"", version=0))},
                     timeout_ms=150),
               _step("hello", _ack(echo_device_id=0x1234), seq=5, params={"device_id": 0x1234})],
              "major"),
    ]

    # ---------------- state ----------------
    cases += [
        _case("TC-ST-001", "状态：未握手 GET_STATUS 应 NACK", "state", ["REQ-010"],
              [_step("get_status", _nack(codec.E_STATE, 1), seq=1)], "critical"),
        _case("TC-ST-002", "状态：未握手 GET_CONFIG 应 NACK", "state", ["REQ-010"],
              [_step("get_config", _nack(codec.E_STATE, 3), seq=1)], "critical"),
        _case("TC-ST-003", "状态：未握手 SET_CONFIG 应 NACK", "state", ["REQ-010"],
              [_step("set_config", _nack(codec.E_STATE, 2), seq=1,
                     params={"mode": 1, "sample_rate_hz": 100})], "critical"),
        _case("TC-ST-004", "状态：未握手 STREAM 应 NACK", "state", ["REQ-010"],
              [_step("stream", _nack(codec.E_STATE, 4), seq=1, params={"sample": 1.0})],
              "critical"),
        _case("TC-ST-005", "状态：READY 下 STREAM 应 NACK", "state", ["REQ-010"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("stream", _nack(codec.E_STATE, 4), seq=2, params={"sample": 1.0})],
              "critical"),
        _case("TC-ST-006", "状态：STREAMING 后 HELLO 热复位回 READY", "state", ["REQ-010"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("hello", _ack(echo_device_id=0x1234), seq=3, params={"device_id": 0x1234}),
               _step("get_status", _status(), seq=4)], "major"),
        _case("TC-ST-007", "状态：mode=0 后 STREAM 应 NACK", "state", ["REQ-010"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 0, "sample_rate_hz": 100}),
               _step("stream", _nack(codec.E_STATE, 4), seq=3, params={"sample": 1.0})],
              "major"),
    ]

    # ---------------- recovery ----------------
    cases += [
        _case("TC-RC-001", "恢复：CRC 错误后仍能握手", "recovery", ["REQ-003", "REQ-013"],
              [_step("raw", NONE, seq=1, params={"hex": _corrupt(codec.build_get_status(1), 8)},
                     timeout_ms=150),
               _step("hello", _ack(echo_device_id=0x1234), seq=2, params={"device_id": 0x1234})],
              "critical"),
        _case("TC-RC-002", "恢复：CRC 错误后仍能查询状态", "recovery", ["REQ-013"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("raw", NONE, seq=2, params={"hex": _corrupt(codec.build_get_status(2), 8)},
                     timeout_ms=150),
               _step("get_status", _status(), seq=3)], "critical"),
        _case("TC-RC-003", "恢复：非法版本帧后仍能握手", "recovery", ["REQ-001", "REQ-013"],
              [_step("raw", NONE, seq=1,
                     params={"hex": _hex(codec.encode_frame(codec.HELLO, 1, b"\x00\x00\x00\x01", version=9))},
                     timeout_ms=150),
               _step("hello", _ack(echo_device_id=0x1234), seq=2, params={"device_id": 0x1234})],
              "major"),
        _case("TC-RC-004", "恢复：超长帧后仍能握手", "recovery", ["REQ-013", "REQ-017"],
              [_step("raw", NONE, seq=1,
                     params={"hex": _hex(struct.pack(">HBBHH", codec.SYNC, 1, codec.GET_STATUS, 1, 300)
                                         + b"\x00" * 6)}, timeout_ms=150),
               _sleep(300),
               _step("hello", _ack(echo_device_id=0x1234), seq=2, params={"device_id": 0x1234})],
              "major"),
        _case("TC-RC-005", "恢复：未知类型 NACK 后仍能握手", "recovery", ["REQ-012", "REQ-013"],
              [_step("raw", _nack(codec.E_TYPE, 0x42), seq=1, params=_raw(0x42, 1, b"")),
               _step("hello", _ack(echo_device_id=0x1234), seq=2, params={"device_id": 0x1234})],
              "major"),
    ]

    # ---------------- byte order ----------------
    cases += [
        _case("TC-BO-001", "字节序：rate=500 小端写入并回读", "byteorder", ["REQ-004", "REQ-009"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 500}),
               _step("get_config", _config(1, 500), seq=3)], "critical"),
        _case("TC-BO-002", "字节序：rate=1000 小端写入并回读", "byteorder", ["REQ-004", "REQ-009"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 1000}),
               _step("get_config", _config(1, 1000), seq=3)], "critical"),
        _case("TC-BO-003", "字节序：seq 大端回显 65535", "byteorder", ["REQ-004", "REQ-006"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("get_status", _status(), seq=0xFFFF)], "critical"),
        _case("TC-BO-004", "字节序：seq=0 回显", "byteorder", ["REQ-004", "REQ-006"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=0, params={"device_id": 0x1234})],
              "major"),
        _case("TC-BO-005", "字节序：长度字段大端 256", "byteorder", ["REQ-002", "REQ-004"],
              [_step("raw", _nack(codec.E_TYPE, 0x42), seq=1,
                     params=_raw(0x42, 1, b"\x00" * 256))], "major"),
    ]

    # ---------------- float ----------------
    cases += [
        _case("TC-F-001", "浮点：temperature 25.5 大端编码", "float", ["REQ-005"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("get_status", {"kind": "frame", "msg_type": codec.GET_STATUS,
                                    "fields": {"temperature_c": 25.5},
                                    "payload_hex": "01 00 41 CC 00 00 0C E4 00"}, seq=2)],
              "critical"),
        _case("TC-F-002", "浮点：STREAM 12.75 后温度一致", "float", ["REQ-005", "REQ-008"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("stream", _ack(), seq=3, params={"sample": 12.75}),
               _step("get_status", _status_stream(12.75), seq=4)],
              "critical"),
        _case("TC-F-003", "浮点：负值 -10.25", "float", ["REQ-005"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("stream", _ack(), seq=3, params={"sample": -10.25}),
               _step("get_status", _status_stream(-10.25), seq=4)],
              "major"),
        _case("TC-F-004", "浮点：边界 125.0", "boundary", ["REQ-005"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("stream", _ack(), seq=3, params={"sample": 125.0}),
               _step("get_status", _status_stream(125.0), seq=4)],
              "major"),
        _case("TC-F-005", "浮点：边界 -40.0", "boundary", ["REQ-005"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("stream", _ack(), seq=3, params={"sample": -40.0}),
               _step("get_status", _status_stream(-40.0), seq=4)],
              "major"),
        _case("TC-F-006", "浮点：极小值 1e-06 与容差", "float", ["REQ-005"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("set_config", _ack(), seq=2, params={"mode": 1, "sample_rate_hz": 100}),
               _step("stream", _ack(), seq=3, params={"sample": 1e-06}),
               _step("get_status", _status_stream(1e-06), seq=4)],
              "minor"),
    ]

    # ---------------- continuous ----------------
    burst_status = b"".join(codec.build_get_status(seq) for seq in range(2, 7))
    cases += [
        _case("TC-CT-001", "连续帧：一次写入 5 个请求逐个响应", "continuous", ["REQ-014"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("raw", [_with_seq(_status(), seq) for seq in range(2, 7)], seq=2,
                     params={"hex": _hex(burst_status)}, timeout_ms=300)], "critical"),
        _case("TC-CT-002", "连续帧：HELLO+STATUS+SET_CONFIG 合并一次写入", "continuous", ["REQ-014"],
              [_step("raw", [_with_seq(_ack(echo_device_id=0x1234), 1),
                             _with_seq(_status(), 2), _with_seq(_ack(), 3)], seq=1,
                     params={"hex": _hex(codec.build_hello(0x1234, 1)
                                         + codec.build_get_status(2)
                                         + codec.build_set_config(1, 100, 3))},
                     timeout_ms=300)], "critical"),
        _case("TC-CT-003", "连续帧：两个 HELLO 背靠背", "continuous", ["REQ-014", "REQ-007"],
              [_step("raw", [_with_seq(_ack(echo_device_id=0x1234), 1),
                             _with_seq(_ack(echo_device_id=0x1234), 2)], seq=1,
                     params={"hex": _hex(codec.build_hello(0x1234, 1)
                                         + codec.build_hello(0x1234, 2))}, timeout_ms=300)],
              "major"),
    ]

    # ---------------- segmentation ----------------
    hello_frame = codec.build_hello(0x1234, 1)
    status_frame = codec.build_get_status(2)
    cases += [
        _case("TC-SG-001", "分段：HELLO 拆成 3 个字节块", "segmentation", ["REQ-015"],
              [_step("raw", _ack(echo_device_id=0x1234), seq=1,
                     params={"hex": _hex(hello_frame)}, split=[2, 3], timeout_ms=250)],
              "critical"),
        _case("TC-SG-002", "分段：HELLO 每 2 字节一块", "segmentation", ["REQ-015"],
              [_step("raw", _ack(echo_device_id=0x1234), seq=1,
                     params={"hex": _hex(hello_frame)}, split=[2, 4, 6, 8, 10, 12],
                     timeout_ms=300)], "major"),
        _case("TC-SG-003", "分段：握手后 STATUS 请求拆分", "segmentation", ["REQ-015"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("raw", _status(), seq=2, params={"hex": _hex(status_frame)},
                     split=[1, 3, 5], timeout_ms=250)], "major"),
        _case("TC-SG-004", "分段：两个连续帧在奇数字节处切开", "segmentation", ["REQ-014", "REQ-015"],
              [_step("raw", _ack(echo_device_id=0x1234), seq=1,
                     params={"hex": _hex(hello_frame)}, timeout_ms=250),
               _step("raw", [_with_seq(_status(), 1), _with_seq(_status(), 2)], seq=2,
                     params={"hex": _hex(codec.build_get_status(1) + codec.build_get_status(2))},
                     split=[13, 15], timeout_ms=300)], "major"),
    ]

    # ---------------- transports ----------------
    cases += [
        _case("TC-TR-001", "传输：TCP 正常握手与状态", "transport", ["REQ-008", "REQ-016"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("get_status", _status(), seq=2)], "critical", channel="tcp"),
        _case("TC-TR-002", "传输：UDP 正常握手与状态", "transport", ["REQ-008", "REQ-016"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("get_status", _status(), seq=2)], "critical", channel="udp"),
        _case("TC-TR-003", "传输：虚拟串口正常握手与状态", "transport", ["REQ-008", "REQ-016"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234}),
               _step("get_status", _status(), seq=2)], "critical", channel="serial"),
        _case("TC-TR-004", "传输：TCP 分段握手", "transport", ["REQ-015"],
              [_step("raw", _ack(echo_device_id=0x1234), seq=1,
                     params={"hex": _hex(hello_frame)}, split=[3, 7], timeout_ms=300)],
              "major", channel="tcp"),
        _case("TC-TR-005", "传输：真实 COM3 无授权时应阻断", "transport", ["REQ-016"],
              [_step("hello", _ack(echo_device_id=0x1234), seq=1, params={"device_id": 0x1234})],
              "minor", channel="serial_com",
              precondition="需要真实串口与操作系统授权；本轮明确不连接硬件"),
    ]

    # Re-tag requirement ids that exist in the spec; fail loudly if not.
    known = set(req_ids)
    for case in cases:
        for rid in case["requirement_ids"]:
            if rid not in known:
                raise ValueError("用例引用未知需求: %s" % rid)
    return cases


def _corrupt(frame: bytes, bit_index: int) -> str:
    data = bytearray(frame)
    data[bit_index] ^= 0x01
    return _hex(bytes(data))


def build_case_document(spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    spec = spec or specmod.load_protocol()
    cases = build_cases(spec)
    req_ids = [r["id"] for r in specmod.requirements(spec)]
    errors = []
    for case in cases:
        errors.extend(specmod.validate_case(case, req_ids))
    doc = {
        "schema": "agenthub.testing.case-set/1",
        "protocol": spec.get("protocol_id"),
        "source": "specs/snap1_protocol.json",
        "generated_by": "agenthub_testing.design",
        "oracle": "public-spec-only",
        "case_count": len(cases),
        "requirement_count": len(req_ids),
        "validation": {"ok": not errors, "errors": errors},
        "cases": cases,
    }
    return doc
