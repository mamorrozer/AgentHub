"""操作审计：每次工具调用写一行 JSONL，字段固定。

必需字段（任务书要求）：目标应用、工作空间、截图编号、动作、结果、超时、证据。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

OPERATION_SCHEMA = "agenthub.cu.operation/1"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AuditLog:
    def __init__(self, path, *, task_id: str, session_id: str, workspace: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.task_id = task_id
        self.session_id = session_id
        self.workspace = workspace
        self._seq = 0
        self._screenshot_seq = 0
        # 续写已有日志时接着编号，避免同一文件重复 seq
        if self.path.is_file():
            self._seq = sum(1 for _ in self.path.open("r", encoding="utf-8", errors="replace"))

    def next_screenshot_id(self) -> str:
        self._screenshot_seq += 1
        return "shot_%04d" % self._screenshot_seq

    def record(self, *, action: str, target: dict | None, result: str,
               params: dict | None = None, backend: str | None = None,
               screenshot_id: str | None = None, timeout_ms: int | None = None,
               duration_ms: int | None = None, evidence: list[str] | None = None,
               error: dict | None = None, operation_id: str | None = None) -> dict:
        self._seq += 1
        operation = {
            "schema": OPERATION_SCHEMA,
            "seq": self._seq,
            "operation_id": operation_id or "op_%s_%04d" % (self.session_id, self._seq),
            "at": utc_now(),
            "task_id": self.task_id,
            "session_id": self.session_id,
            "workspace": self.workspace,
            "target_app": target or {},
            "screenshot_id": screenshot_id,
            "action": action,
            "params": params or {},
            "backend": backend,
            "result": result,
            "timeout_ms": timeout_ms,
            "duration_ms": duration_ms,
            "evidence": evidence or [],
            "error": error,
            "pid": os.getpid(),
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(operation, ensure_ascii=False, sort_keys=True) + "\n")
        return operation


def wall_ms(start_time: float) -> int:
    return max(0, int((time.time() - start_time) * 1000))
