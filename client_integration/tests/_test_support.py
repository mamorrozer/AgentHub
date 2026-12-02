# -*- coding: utf-8 -*-
"""离线测试公共支撑：导入引导与最小桩对象。

本模块只做路径注入和纯内存对象，不启动进程、不读凭据、不改系统权限。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
for _path in (str(ROOT), str(TESTS), str(ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

# bootstrap 会把 vendor/task27_src、vendor、src、.deps 注入 sys.path。
import client_integration.bootstrap  # noqa: E402,F401

from client_integration import broker_bridge, personal_local, pipeline  # noqa: E402
from agenthub_workers import parsers  # noqa: E402
from agenthub_workers.adapters import OpenCodeWorkerAdapter, WorkBuddyManualAdapter  # noqa: E402
from agenthub_workers.stdio import extract_json_objects  # noqa: E402
from agenthub_workers.ids import run_dir_name  # noqa: E402
from launch_broker.binding import sha256_file as broker_sha256_file  # noqa: E402
from agenthub_workers.storage import sha256_file as worker_sha256_file  # noqa: E402


class BridgeStub:
    """只提供 broker_bridge 证据方法所需的最小接口（不构造真实 broker）。"""

    def __init__(self):
        self.calls = []

    def _record(self, op, detail):
        self.calls.append({"op": op, "detail": detail})


class FakeHostBroker:
    """满足 HostLaunchBrokerPort 形状的内存桩，绝不启动真实进程。"""

    is_host_broker = True
    test_only = False

    def __init__(self):
        self.calls = []

    def doctor(self):
        return {"status": "READY", "reason_code": "OK",
                "host_fact_verification": "VERIFIED", "detail": "in-memory stub"}

    def prepare(self, request):
        return {"state": "PREPARED", "prepared_id": "prep-stub",
                "host_authorized": True}

    def start(self, prepared):
        return {"state": "NOT_STARTED", "started": False,
                "reason_code": "PROCESS_NOT_STARTED"}

    def poll(self, handle):
        return {"state": "RUNNING", "started": True}

    def cancel(self, handle):
        return {"state": "NOT_STARTED", "started": False}

    def reconcile(self, handle):
        return {"state": "NOT_STARTED", "started": False}

    def cleanup(self, handle):
        return {"state": "CLEANED", "started": True}


__all__ = [
    "ROOT", "TESTS", "broker_bridge", "personal_local", "pipeline", "parsers",
    "OpenCodeWorkerAdapter", "WorkBuddyManualAdapter", "extract_json_objects",
    "run_dir_name",
    "broker_sha256_file", "worker_sha256_file", "BridgeStub", "FakeHostBroker",
]
