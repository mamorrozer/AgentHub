# -*- coding: utf-8 -*-
"""Transport adapters: loopback, TCP, UDP, virtual serial and blocked serial.

Real COM ports are deliberately not opened: the demo has no hardware and no
authorisation, so the serial_com channel always reports BLOCKED instead of
bypassing the OS boundary.
"""
from __future__ import annotations

import socket
import threading
import time
from functools import partial
from typing import Optional

from targets import devices


class TransportBlocked(RuntimeError):
    """Raised when a channel cannot be executed safely."""


class Session:
    channel = "?"
    endpoint = ""

    def send(self, data: bytes) -> None:
        raise NotImplementedError

    def recv(self, timeout: float) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass


class LoopbackSession(Session):
    channel = "loopback"
    endpoint = "in-process"

    def __init__(self, target_id: str) -> None:
        self.device = devices.make_device(target_id)
        self.rx = b""

    def send(self, data: bytes) -> None:
        for reply in self.device.feed(data):
            self.rx += reply

    def recv(self, timeout: float) -> bytes:
        data, self.rx = self.rx, b""
        return data


class TcpSession(Session):
    channel = "tcp"

    def __init__(self, port: int, host: str = "127.0.0.1") -> None:
        self.endpoint = "tcp://%s:%d" % (host, port)
        self.sock = socket.create_connection((host, port), timeout=1.0)
        self.sock.settimeout(0.02)

    def send(self, data: bytes) -> None:
        self.sock.sendall(data)

    def recv(self, timeout: float) -> bytes:
        deadline = time.time() + max(0.01, timeout)
        data = b""
        last = time.time()
        while time.time() < deadline:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                if data and time.time() - last > 0.03:
                    break
                continue
            except OSError:
                break
            if not chunk:
                break
            data += chunk
            last = time.time()
        return data

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class UdpSession(Session):
    channel = "udp"

    def __init__(self, port: int, host: str = "127.0.0.1") -> None:
        self.endpoint = "udp://%s:%d" % (host, port)
        self.addr = (host, port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.02)

    def send(self, data: bytes) -> None:
        self.sock.sendto(data, self.addr)

    def recv(self, timeout: float) -> bytes:
        deadline = time.time() + max(0.01, timeout)
        data = b""
        last = time.time()
        while time.time() < deadline:
            try:
                chunk, _ = self.sock.recvfrom(4096)
            except socket.timeout:
                if data and time.time() - last > 0.03:
                    break
                continue
            except OSError:
                break
            data += chunk
            last = time.time()
        return data

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class SerialSession(Session):
    channel = "serial"

    def __init__(self, target_id: str) -> None:
        self.uart = devices.VirtualUart(partial(devices.make_device, target_id))
        self.endpoint = "virtual-uart"

    def send(self, data: bytes) -> None:
        self.uart.write(data)

    def recv(self, timeout: float) -> bytes:
        return self.uart.read(timeout)


class BlockedSession(Session):
    channel = "serial_com"

    def __init__(self, reason: str) -> None:
        self.endpoint = "COM3"
        self.reason = reason

    def send(self, data: bytes) -> None:
        raise TransportBlocked(self.reason)

    def recv(self, timeout: float) -> bytes:
        raise TransportBlocked(self.reason)


class TargetRuntime:
    """Starts loopback TCP/UDP servers for one target; no scheduler involved."""

    def __init__(self, target_id: str) -> None:
        self.target_id = target_id
        self.server: Optional[devices.DeviceServer] = None
        self.port = 0

    def start(self, need_tcp: bool, need_udp: bool) -> None:
        if not (need_tcp or need_udp):
            return
        self.server = devices.DeviceServer(partial(devices.make_device, self.target_id),
                                           tcp=need_tcp, udp=need_udp)
        self.port = self.server.start()

    def session(self, channel: str) -> Session:
        if channel == "loopback":
            return LoopbackSession(self.target_id)
        if channel == "tcp":
            if not self.server:
                raise TransportBlocked("TCP 服务器未启动")
            return TcpSession(self.port)
        if channel == "udp":
            if not self.server:
                raise TransportBlocked("UDP 服务器未启动")
            return UdpSession(self.port)
        if channel == "serial":
            return SerialSession(self.target_id)
        if channel == "serial_com":
            raise TransportBlocked("真实 COM3 未授权且未连接硬件；按策略阻断，不绕过 OS 隔离")
        raise TransportBlocked("未知通道: %s" % channel)

    def stop(self) -> None:
        if self.server:
            self.server.stop()
            self.server = None
