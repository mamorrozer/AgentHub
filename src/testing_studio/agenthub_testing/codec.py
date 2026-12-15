# -*- coding: utf-8 -*-
"""SNAP-1 wire codec: frame build, parse and stream splitting.

The codec is the single reference implementation used by the test generator,
the executor and the target devices.  It only implements the public spec; it
never encodes knowledge about defects.
"""
from __future__ import annotations

import struct
from typing import Any, Dict, List, Optional, Sequence, Tuple

SYNC = 0xA55A
VERSION = 1
MAX_PAYLOAD = 256
OVERHEAD = 10

HELLO = 0x01
GET_STATUS = 0x02
SET_CONFIG = 0x03
GET_CONFIG = 0x04
STREAM = 0x05
ACK = 0x06
NACK = 0x07

MSG_NAMES = {
    HELLO: "HELLO",
    GET_STATUS: "GET_STATUS",
    SET_CONFIG: "SET_CONFIG",
    GET_CONFIG: "GET_CONFIG",
    STREAM: "STREAM",
    ACK: "ACK",
    NACK: "NACK",
}
MSG_CODES = {v: k for k, v in MSG_NAMES.items()}

STATES = {"BOOT": 0, "READY": 1, "STREAMING": 2, "FAULT": 3}
STATE_NAMES = {v: k for k, v in STATES.items()}

E_TYPE = 1
E_PARAM = 2
E_STATE = 3
E_LEN = 4
ERROR_NAMES = {E_TYPE: "E_TYPE", E_PARAM: "E_PARAM", E_STATE: "E_STATE", E_LEN: "E_LEN"}


def crc16_ccitt_false(data: bytes) -> int:
    """CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def encode_frame(msg_type: int, seq: int, payload: bytes = b"",
                 version: int = VERSION, sync: int = SYNC,
                 payload_len: Optional[int] = None,
                 crc_value: Optional[int] = None) -> bytes:
    """Build a spec-conformant frame.

    ``payload_len`` / ``crc_value`` are explicit fault-injection hooks used only
    by the synthetic target variants; the default path is always strict.
    """
    seq &= 0xFFFF
    declared = len(payload) if payload_len is None else int(payload_len)
    if not 0 <= declared <= 0xFFFF:
        raise ValueError("payload_len 超出 u16")
    body = struct.pack(">BBHH", version & 0xFF, msg_type & 0xFF, seq, declared) + payload
    crc = crc16_ccitt_false(body) if crc_value is None else (crc_value & 0xFFFF)
    return struct.pack(">H", sync & 0xFFFF) + body + struct.pack(">H", crc)


def _u16be(value: int) -> bytes:
    return struct.pack(">H", value & 0xFFFF)


def f32_be(value: float) -> bytes:
    return struct.pack(">f", float(value))


def f32_le(value: float) -> bytes:
    return struct.pack("<f", float(value))


def build_hello(device_id: int = 0x1234, seq: int = 1) -> bytes:
    return encode_frame(HELLO, seq, struct.pack(">I", device_id & 0xFFFFFFFF))


def build_get_status(seq: int = 2) -> bytes:
    return encode_frame(GET_STATUS, seq, b"")


def build_set_config(mode: int, sample_rate_hz: int, seq: int = 3,
                     reserved: int = 0) -> bytes:
    # sample_rate_hz is little-endian by spec; pack fields explicitly.
    payload = (bytes([mode & 0xFF])
               + struct.pack("<H", sample_rate_hz & 0xFFFF)
               + bytes([reserved & 0xFF]))
    return encode_frame(SET_CONFIG, seq, payload)


def build_get_config(seq: int = 4) -> bytes:
    return encode_frame(GET_CONFIG, seq, b"")


def build_stream(sample: float, seq: int = 5) -> bytes:
    return encode_frame(STREAM, seq, f32_be(sample))


def build_nack(seq: int, code: int, detail: int = 0) -> bytes:
    return encode_frame(NACK, seq, bytes([code & 0xFF, detail & 0xFF]))


def build_raw(msg_type: int, seq: int, payload: bytes) -> bytes:
    return encode_frame(msg_type, seq, payload)


REQUEST_BUILDERS = {
    "hello": lambda params, seq: build_hello(int(params.get("device_id", 0x1234)), seq),
    "get_status": lambda params, seq: build_get_status(seq),
    "set_config": lambda params, seq: build_set_config(
        int(params.get("mode", 0)), int(params.get("sample_rate_hz", 100)), seq,
        int(params.get("reserved", 0))),
    "get_config": lambda params, seq: build_get_config(seq),
    "stream": lambda params, seq: build_stream(float(params.get("sample", 0.0)), seq),
}


def build_request(op: str, params: Optional[Dict[str, Any]], seq: int) -> bytes:
    if op == "raw":
        return bytes.fromhex(str((params or {}).get("hex", "")).replace(" ", ""))
    if op not in REQUEST_BUILDERS:
        raise ValueError("未知请求操作: %s" % op)
    return REQUEST_BUILDERS[op](params or {}, seq)


def parse_payload(msg_type: int, payload: bytes) -> Dict[str, Any]:
    """Best-effort field decode; never raises on a malformed payload."""
    out: Dict[str, Any] = {"raw_hex": payload.hex()}
    try:
        if msg_type == GET_STATUS:
            if len(payload) >= 9:
                state = payload[0]
                flags = payload[1]
                temp_raw = payload[2:6]
                temp = struct.unpack(">f", temp_raw)[0]
                voltage = struct.unpack(">H", payload[6:8])[0]
                out.update({
                    "state": state,
                    "state_name": STATE_NAMES.get(state, "UNKNOWN"),
                    "flags": flags,
                    "temperature_c": round(temp, 6),
                    "temperature_raw": temp_raw.hex(),
                    "voltage_mv": voltage,
                    "error_code": payload[8],
                })
            else:
                out["decode_error"] = "STATUS payload 长度 %d < 9" % len(payload)
        elif msg_type == GET_CONFIG:
            if len(payload) >= 4:
                out.update({
                    "mode": payload[0],
                    "sample_rate_hz": struct.unpack("<H", payload[1:3])[0],
                    "reserved": payload[3],
                })
            else:
                out["decode_error"] = "CONFIG payload 长度 %d < 4" % len(payload)
        elif msg_type == SET_CONFIG:
            if len(payload) >= 4:
                out.update({
                    "mode": payload[0],
                    "sample_rate_hz": struct.unpack("<H", payload[1:3])[0],
                    "reserved": payload[3],
                })
        elif msg_type == HELLO:
            if len(payload) >= 4:
                out["device_id"] = struct.unpack(">I", payload[0:4])[0]
        elif msg_type == ACK:
            if len(payload) >= 8:
                out.update({
                    "echo_device_id": struct.unpack(">I", payload[0:4])[0],
                    "fw_version": struct.unpack(">H", payload[4:6])[0],
                    "max_payload": struct.unpack(">H", payload[6:8])[0],
                })
        elif msg_type == NACK:
            if len(payload) >= 2:
                out.update({"code": payload[0], "detail": payload[1],
                            "code_name": ERROR_NAMES.get(payload[0], "E_UNKNOWN")})
            else:
                out["decode_error"] = "NACK payload 长度 %d < 2" % len(payload)
    except (struct.error, ValueError) as exc:  # noqa: BLE001
        out["decode_error"] = "%s: %s" % (type(exc).__name__, exc)
    return out


def parse_frame(data: bytes) -> Dict[str, Any]:
    """Parse one frame and report structural violations instead of raising."""
    result: Dict[str, Any] = {
        "length": len(data),
        "violations": [],
        "crc_valid": None,
        "length_consistent": None,
    }
    if len(data) < 2:
        result["violations"].append("frame_short")
        return result
    sync = struct.unpack(">H", data[0:2])[0]
    result["sync"] = sync
    if sync != SYNC:
        result["violations"].append("sync_invalid")
    if len(data) < OVERHEAD:
        result["violations"].append("frame_short")
        return result
    version = data[2]
    msg_type = data[3]
    seq = struct.unpack(">H", data[4:6])[0]
    declared = struct.unpack(">H", data[6:8])[0]
    result.update({
        "version": version,
        "msg_type": msg_type,
        "msg_name": MSG_NAMES.get(msg_type, "UNKNOWN"),
        "seq": seq,
        "declared_len": declared,
    })
    if version != VERSION:
        result["violations"].append("version_invalid")
    total_needed = OVERHEAD + declared
    available = len(data) - 8
    real_payload_len = min(declared, max(0, available))
    payload = data[8:8 + real_payload_len]
    crc_offset = 8 + declared
    if len(data) < total_needed:
        result["violations"].append("frame_truncated")
        result["length_consistent"] = False
        result["payload"] = parse_payload(msg_type, payload)
    else:
        payload = data[8:8 + declared]
        crc_bytes = data[crc_offset:crc_offset + 2]
        calc = crc16_ccitt_false(data[2:crc_offset])
        result["crc"] = struct.unpack(">H", crc_bytes)[0]
        result["crc_calculated"] = calc
        result["crc_valid"] = result["crc"] == calc
        if not result["crc_valid"]:
            result["violations"].append("crc_invalid")
        trailing = len(data) - total_needed
        if trailing:
            result["trailing_bytes"] = trailing
            result["violations"].append("trailing_bytes")
        result["length_consistent"] = True
        result["payload"] = parse_payload(msg_type, payload)
    if declared > MAX_PAYLOAD:
        result["violations"].append("payload_oversize")
    return result


def split_frames(data: bytes) -> List[Dict[str, Any]]:
    """Split a byte stream into frames by scanning for sync + declared length."""
    frames: List[Dict[str, Any]] = []
    index = 0
    length = len(data)
    while index < length:
        if data[index:index + 2] != b"\xA5\x5A":
            index += 1
            continue
        if index + OVERHEAD > length:
            frames.append(parse_frame(data[index:]))
            break
        declared = struct.unpack(">H", data[index + 6:index + 8])[0]
        end = index + OVERHEAD + declared
        if declared > MAX_PAYLOAD or end > length:
            frames.append(parse_frame(data[index:]))
            break
        frames.append(parse_frame(data[index:end]))
        index = end
    return frames


def frame_hex(data: bytes) -> str:
    return " ".join("%02X" % b for b in data)
