# -*- coding: utf-8 -*-
"""Synthetic SNAP-1 node targets.

Every class here is a *synthetic* device built for this workbench.  The
variants are deliberately different behaviours; no defect manifest is shipped
in or read by the testing engine, so black-box runs can only observe protocol
behaviour.
"""
from __future__ import annotations

import json
import random
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from agenthub_testing import codec


class Device:
    """Reference implementation of SNAP-1."""

    fw_version = 0x0102
    max_payload = codec.MAX_PAYLOAD

    def __init__(self) -> None:
        self.state = codec.STATES["BOOT"]
        self.mode = 0
        self.sample_rate_hz = 100
        self.temperature_c = 25.5
        self.voltage_mv = 3300
        self.error_code = 0
        self.buffer = b""
        self.dead = False
        self.last_rx = 0.0
        self.buffer_timeout = 0.25

    # ---------------- frame assembly ----------------
    def feed(self, chunk: bytes) -> List[bytes]:
        """Consume a byte chunk and return the response frames it produced."""
        if self.dead:
            return []
        now = time.time()
        if self.buffer and now - self.last_rx > self.buffer_timeout:
            self.buffer = b""
        self.last_rx = now
        self.buffer += chunk
        responses: List[bytes] = []
        while True:
            frame = self._take_frame()
            if frame is None:
                break
            reply = self.handle_frame(*frame)
            if reply:
                responses.append(reply)
        return responses

    def _take_frame(self) -> Optional[Tuple[int, int, bytes]]:
        data = self.buffer
        if len(data) < codec.OVERHEAD:
            return None
        if data[0:2] != b"\xA5\x5A":
            # resync: drop one byte and retry
            self.buffer = data[1:]
            return self._take_frame()
        declared = struct.unpack(">H", data[6:8])[0]
        if declared > self.max_payload:
            # Oversize: drop the header; documented drop, keep the device alive.
            self.buffer = data[codec.OVERHEAD:]
            return None
        total = codec.OVERHEAD + declared
        if len(data) < total:
            return None
        frame = data[:total]
        self.buffer = data[total:]
        parsed = codec.parse_frame(frame)
        if any(v in parsed["violations"] for v in
               ("sync_invalid", "version_invalid", "crc_invalid", "frame_short")):
            return self._on_bad_frame(parsed)
        return (parsed["msg_type"], parsed["seq"], frame[8:8 + declared])

    def _on_bad_frame(self, parsed: Dict[str, Any]) -> None:
        return None

    # ---------------- protocol handling ----------------
    def handle_frame(self, msg_type: int, seq: int, payload: bytes) -> Optional[bytes]:
        if msg_type == codec.HELLO:
            if len(payload) != 4:
                return self._nack(seq, codec.E_LEN, len(payload))
            device_id = struct.unpack(">I", payload)[0]
            self.state = codec.STATES["READY"]
            self.error_code = 0
            body = struct.pack(">IHH", device_id, self.fw_version, self.max_payload)
            return self._respond(codec.ACK, seq, body)
        if msg_type == codec.GET_STATUS:
            if self.state == codec.STATES["BOOT"]:
                return self._nack(seq, codec.E_STATE, 1)
            return self._respond(codec.GET_STATUS, seq, self._status_payload())
        if msg_type == codec.SET_CONFIG:
            if self.state == codec.STATES["BOOT"]:
                return self._nack(seq, codec.E_STATE, 2)
            if len(payload) != 4:
                return self._nack(seq, codec.E_LEN, len(payload))
            mode = payload[0]
            rate = struct.unpack("<H", payload[1:3])[0]
            reserved = payload[3]
            if mode not in (0, 1):
                return self._nack(seq, codec.E_PARAM, 1)
            if not 1 <= rate <= 1000:
                return self._nack(seq, codec.E_PARAM, 2)
            if reserved != 0:
                return self._nack(seq, codec.E_PARAM, 3)
            self.mode = mode
            self.sample_rate_hz = rate
            self.state = (codec.STATES["STREAMING"] if mode == 1
                          else codec.STATES["READY"])
            return self._respond(codec.ACK, seq, b"")
        if msg_type == codec.GET_CONFIG:
            if self.state == codec.STATES["BOOT"]:
                return self._nack(seq, codec.E_STATE, 3)
            return self._respond(codec.GET_CONFIG, seq, self._config_payload())
        if msg_type == codec.STREAM:
            if self.state != codec.STATES["STREAMING"]:
                return self._nack(seq, codec.E_STATE, 4)
            if len(payload) != 4:
                return self._nack(seq, codec.E_LEN, len(payload))
            self.temperature_c = struct.unpack(">f", payload)[0]
            return self._respond(codec.ACK, seq, b"")
        return self._nack(seq, codec.E_TYPE, msg_type)

    def _status_payload(self) -> bytes:
        flags = 0
        if self.state == codec.STATES["STREAMING"]:
            flags |= 0x01
        if self.state == codec.STATES["FAULT"]:
            flags |= 0x02
        return (bytes([self.state, flags])
                + codec.f32_be(self.temperature_c)
                + struct.pack(">H", self.voltage_mv)
                + bytes([self.error_code]))

    def _config_payload(self) -> bytes:
        return (bytes([self.mode])
                + struct.pack("<H", self.sample_rate_hz)
                + bytes([0]))

    def _nack(self, seq: int, code: int, detail: int = 0) -> bytes:
        return self._respond(codec.NACK, seq, bytes([code, detail]))

    def _response_seq(self, request_seq: int) -> int:
        return request_seq

    def _respond(self, msg_type: int, seq: int, payload: bytes) -> bytes:
        return codec.encode_frame(msg_type, self._response_seq(seq), payload)


# --------------------------------------------------------------------------
# Behavioural variants.  Names are neutral; no defect description is attached.
# --------------------------------------------------------------------------
class NodeA(Device):
    """Reference node."""


class NodeB(Device):
    """CRC scope variant."""

    def _respond(self, msg_type: int, seq: int, payload: bytes) -> bytes:
        body = struct.pack(">BBHH", codec.VERSION, msg_type, self._response_seq(seq),
                           len(payload)) + payload
        crc = codec.crc16_ccitt_false(payload)  # payload only
        return struct.pack(">H", codec.SYNC) + body + struct.pack(">H", crc)


class NodeC(Device):
    """Length-field variant."""

    def _respond(self, msg_type: int, seq: int, payload: bytes) -> bytes:
        body = struct.pack(">BBHH", codec.VERSION, msg_type, self._response_seq(seq),
                           len(payload) + 2) + payload
        crc = codec.crc16_ccitt_false(body)
        return struct.pack(">H", codec.SYNC) + body + struct.pack(">H", crc)


class NodeD(Device):
    """sample_rate byte-order variant."""

    def handle_frame(self, msg_type: int, seq: int, payload: bytes) -> Optional[bytes]:
        if msg_type == codec.SET_CONFIG and len(payload) == 4 \
                and self.state != codec.STATES["BOOT"]:
            mode = payload[0]
            rate = struct.unpack(">H", payload[1:3])[0]
            self.mode = mode
            self.sample_rate_hz = rate
            self.state = (codec.STATES["STREAMING"] if mode == 1
                          else codec.STATES["READY"])
            return self._respond(codec.ACK, seq, b"")
        return super().handle_frame(msg_type, seq, payload)

    def _config_payload(self) -> bytes:
        return (bytes([self.mode])
                + struct.pack("<H", self.sample_rate_hz)
                + bytes([0]))


class NodeE(Device):
    """temperature float byte-order variant."""

    def _status_payload(self) -> bytes:
        flags = 0
        if self.state == codec.STATES["STREAMING"]:
            flags |= 0x01
        return (bytes([self.state, flags])
                + codec.f32_le(self.temperature_c)
                + struct.pack(">H", self.voltage_mv)
                + bytes([self.error_code]))


class NodeF(Device):
    """State-guard variant."""

    def handle_frame(self, msg_type: int, seq: int, payload: bytes) -> Optional[bytes]:
        if msg_type == codec.GET_STATUS and self.state == codec.STATES["BOOT"]:
            return self._respond(codec.GET_STATUS, seq, self._status_payload())
        return super().handle_frame(msg_type, seq, payload)


class NodeG(Device):
    """Error-recovery variant."""

    def _on_bad_frame(self, parsed: Dict[str, Any]) -> None:
        self.dead = True
        return None


class NodeH(Device):
    """One-frame-per-chunk variant (continuous frames)."""

    def feed(self, chunk: bytes) -> List[bytes]:
        if self.dead:
            return []
        self.buffer += chunk
        frame = self._take_frame()
        if frame is None:
            return []
        reply = self.handle_frame(*frame)
        return [reply] if reply else []


class NodeI(Device):
    """No-reassembly variant (segmented frames)."""

    def feed(self, chunk: bytes) -> List[bytes]:
        if self.dead:
            return []
        data = chunk
        if len(data) < codec.OVERHEAD or data[0:2] != b"\xA5\x5A":
            return []
        declared = struct.unpack(">H", data[6:8])[0]
        if len(data) != codec.OVERHEAD + declared:
            return []
        parsed = codec.parse_frame(data)
        if parsed["violations"]:
            return []
        reply = self.handle_frame(parsed["msg_type"], parsed["seq"], data[8:8 + declared])
        return [reply] if reply else []


class NodeJ(Device):
    """Sequence-number variant."""

    def __init__(self) -> None:
        super().__init__()
        self.tx_seq = 0

    def _response_seq(self, request_seq: int) -> int:
        seq = self.tx_seq
        self.tx_seq = (self.tx_seq + 1) & 0xFF
        return seq


FACTORIES: Dict[str, Callable[[], Device]] = {
    "node_a": NodeA,
    "node_b": NodeB,
    "node_c": NodeC,
    "node_d": NodeD,
    "node_e": NodeE,
    "node_f": NodeF,
    "node_g": NodeG,
    "node_h": NodeH,
    "node_i": NodeI,
    "node_j": NodeJ,
}


def make_device(name: str) -> Device:
    if name not in FACTORIES:
        raise KeyError("未知合成靶标: %s" % name)
    return FACTORIES[name]()


# --------------------------------------------------------------------------
# Servers (TCP / UDP) and an in-process virtual UART
# --------------------------------------------------------------------------
class DeviceServer:
    """One synthetic node exposed on loopback TCP + UDP."""

    def __init__(self, factory: Callable[[], Device], host: str = "127.0.0.1",
                 tcp: bool = True, udp: bool = True) -> None:
        self.factory = factory
        self.host = host
        self.tcp = tcp
        self.udp = udp
        self.port = 0
        self._tcp_sock: Optional[socket.socket] = None
        self._udp_sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []
        self._udp_devices: Dict[Any, Device] = {}

    def start(self) -> int:
        last_error: Optional[OSError] = None
        for _attempt in range(16):
            port = random.randint(20000, 60000)
            self._tcp_sock = None
            self._udp_sock = None
            self._threads = []
            try:
                if self.tcp:
                    self._tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    self._tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    self._tcp_sock.bind((self.host, port))
                    self._tcp_sock.listen(8)
                if self.udp:
                    self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    self._udp_sock.bind((self.host, port))
                self.port = port
                break
            except OSError as exc:
                last_error = exc
                for sock in (self._tcp_sock, self._udp_sock):
                    if sock is not None:
                        try:
                            sock.close()
                        except OSError:
                            pass
                time.sleep(0.05)
        else:
            raise last_error or OSError("无法绑定回环测试端口")
        if self.tcp:
            self._threads.append(threading.Thread(target=self._serve_tcp, daemon=True))
        if self.udp:
            self._threads.append(threading.Thread(target=self._serve_udp, daemon=True))
        for thread in self._threads:
            thread.start()
        time.sleep(0.03)
        return self.port

    def _serve_tcp(self) -> None:
        while not self._stop.is_set():
            try:
                self._tcp_sock.settimeout(0.2)
                conn, _ = self._tcp_sock.accept()
            except (socket.timeout, OSError):
                continue
            thread = threading.Thread(target=self._handle_conn, args=(conn,), daemon=True)
            thread.start()

    def _handle_conn(self, conn: socket.socket) -> None:
        device = self.factory()
        with conn:
            conn.settimeout(0.2)
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                for reply in device.feed(chunk):
                    try:
                        conn.sendall(reply)
                    except OSError:
                        return

    def _serve_udp(self) -> None:
        while not self._stop.is_set():
            try:
                self._udp_sock.settimeout(0.2)
                data, addr = self._udp_sock.recvfrom(4096)
            except (socket.timeout, OSError):
                continue
            device = self._udp_devices.setdefault(addr, self.factory())
            for reply in device.feed(data):
                try:
                    self._udp_sock.sendto(reply, addr)
                except OSError:
                    break

    def stop(self) -> None:
        self._stop.set()
        for sock in (self._tcp_sock, self._udp_sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=0.5)


class VirtualUart:
    """In-process byte stream with explicit chunk boundaries (serial-like)."""

    def __init__(self, factory: Callable[[], Device]) -> None:
        self.device = factory()
        self.to_device: List[bytes] = []
        self.to_tester: List[bytes] = []
        self.lock = threading.Lock()

    def write(self, chunk: bytes) -> None:
        with self.lock:
            for reply in self.device.feed(chunk):
                self.to_tester.append(reply)

    def read(self, timeout: float) -> bytes:
        deadline = time.time() + max(0.001, timeout)
        data = b""
        while time.time() < deadline:
            with self.lock:
                if self.to_tester:
                    data += self.to_tester.pop(0)
                    continue
            if data:
                break
            time.sleep(0.002)
        return data


def load_target_catalog(root: Optional[Path] = None) -> Dict[str, Any]:
    base = Path(root or Path(__file__).resolve().parents[1])
    path = base / "targets" / "targets.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))
