"""Workspace registry + operation feed.

The registry is a single JSON document (no database). The operation feed is
derived from K06's ``events.jsonl`` - S05 does not invent a second event
vocabulary; it relabels the existing one for the UI and persists a copy so a
closed workspace still has a readable operator log.
"""
from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, List, Optional

from .util import append_jsonl, now_iso, read_json, write_json

_LABELS = {
    "task_start": ("info", "任务开始"),
    "task_ready": ("ok", "浏览器就绪"),
    "task_end": ("info", "任务结束"),
    "navigation": ("info", "导航"),
    "operation": ("info", "操作"),
    "download_event": ("info", "下载请求"),
    "download_saved": ("ok", "下载已保存"),
    "download_error": ("error", "下载失败"),
    "policy_block": ("warn", "策略拦截"),
    "policy_blocked": ("warn", "策略拦截"),
    "pause": ("warn", "已暂停"),
    "resume": ("ok", "已恢复"),
    "profile": ("info", "独立 profile"),
    "popup_page": ("info", "新标签页"),
    "dialog": ("warn", "原生弹窗"),
    "page_error": ("error", "页面脚本错误"),
    "display_move": ("info", "窗口移动"),
    "display_info": ("info", "窗口位置"),
    "redirect_chain": ("warn", "重定向"),
    "websocket_allow": ("info", "WebSocket 放行"),
    "retry": ("warn", "重试"),
    "close_error": ("error", "关闭异常"),
}


class Store(object):
    def __init__(self, config):
        self.config = config
        self.path = os.path.join(config.state_dir, "workspaces.json")
        self._lock = threading.RLock()
        self._doc = read_json(self.path, None) or {"schema": "s05.workspaces/1", "workspaces": {}}
        self._doc.setdefault("workspaces", {})
        self._ops: Dict[str, List[Dict[str, Any]]] = {}
        self._seq = 0
        self._offsets: Dict[str, int] = {}
        self._event_ids: Dict[str, set] = {}

    # -- registry -----------------------------------------------------------
    def all(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._doc["workspaces"].values())
        return sorted(rows, key=lambda r: r.get("createdAt") or "", reverse=True)

    def get(self, ws_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._doc["workspaces"].get(ws_id)

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self._doc["workspaces"][record["wsId"]] = record
            self._doc["updatedAt"] = now_iso()
            write_json(self.path, self._doc)
        return record

    def update(self, ws_id: str, **fields) -> Dict[str, Any]:
        with self._lock:
            record = self._doc["workspaces"].get(ws_id)
            if record is None:
                raise KeyError(ws_id)
            record.update(fields)
            record["updatedAt"] = now_iso()
            self._doc["updatedAt"] = record["updatedAt"]
            write_json(self.path, self._doc)
            return record

    def live_count(self) -> int:
        return len([r for r in self.all() if r.get("state") in ("starting", "running", "paused")])

    # -- operation feed -----------------------------------------------------
    def ops(self, ws_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._ops.get(ws_id, []))

    def ops_since(self, ws_id: str, seq: int) -> List[Dict[str, Any]]:
        with self._lock:
            return [entry for entry in self._ops.get(ws_id, []) if entry["seq"] > seq]

    def ingest(self, ws_id: str, evidence_dir: str) -> List[Dict[str, Any]]:
        """Read new complete lines of events.jsonl and append UI operations."""
        path = os.path.join(evidence_dir, "events.jsonl")
        with self._lock:
            offset = self._offsets.get(ws_id, 0)
            known = self._event_ids.setdefault(ws_id, set())
            new_entries: List[Dict[str, Any]] = []
            if not os.path.isfile(path):
                return new_entries
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                handle.seek(offset)
                chunk = handle.read()
                if chunk and not chunk.endswith("\n"):
                    chunk = chunk[: chunk.rfind("\n") + 1] if "\n" in chunk else ""
                self._offsets[ws_id] = offset + len(chunk)
            for line in chunk.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                key = "%s|%s|%s" % (event.get("ts"), event.get("type"), event.get("op") or "")
                if key in known:
                    continue
                known.add(key)
                entry = self._format(ws_id, event)
                if entry:
                    self._seq += 1
                    entry["seq"] = self._seq
                    new_entries.append(entry)
                    self._ops.setdefault(ws_id, []).append(entry)
                    if len(self._ops[ws_id]) > 400:
                        self._ops[ws_id] = self._ops[ws_id][-400:]
                    append_jsonl(self.config.ops_log_path(ws_id), entry)
            return new_entries

    def _format(self, ws_id: str, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        kind = str(event.get("type") or "event")
        level, label = _LABELS.get(kind, ("info", kind))
        text = label
        detail: Dict[str, Any] = {"event": kind}
        if kind == "operation":
            status = event.get("status")
            level = "ok" if status == "ok" else "error"
            op = event.get("op") or "op"
            summary = event.get("summary")
            duration = event.get("durationMs")
            text = "%s%s" % (op, (" " + str(summary)) if summary else "")
            if duration:
                text += " · %sms" % duration
            if status != "ok":
                text += " · 失败"
                error = event.get("error") or {}
                detail["error"] = error.get("code") or error.get("message")
            detail.update({"op": op, "status": status, "durationMs": duration})
        elif kind == "navigation":
            text = "导航 %s" % (event.get("url") or "")
            detail["url"] = event.get("url")
        elif kind == "download_saved":
            text = "下载 %s (%s B)" % (os.path.basename(str(event.get("path") or "")), event.get("bytes"))
            detail.update({"path": event.get("path"), "bytes": event.get("bytes")})
        elif kind == "download_event":
            text = "下载请求 %s" % (event.get("suggested") or "")
            detail.update({"suggested": event.get("suggested"), "renamed": event.get("renamed")})
        elif kind in ("policy_block", "policy_blocked"):
            level = "warn"
            text = "策略拦截 %s %s" % (event.get("kind") or "", event.get("host") or "")
            detail.update({"host": event.get("host"), "reason": event.get("reason"), "url": event.get("url")})
        elif kind == "display_move":
            bounds = event.get("actual") or {}
            text = "窗口移至 %s,%s %sx%s" % (bounds.get("left"), bounds.get("top"),
                                            bounds.get("width"), bounds.get("height"))
            detail["bounds"] = bounds
        elif kind == "dialog":
            text = "原生弹窗（%s）" % (event.get("type") or "")
            detail["message"] = event.get("message")
        elif kind == "profile":
            text = "独立 profile：%s" % (event.get("mode") or "context")
            detail["profileDir"] = event.get("profileDir")
        elif kind == "popup_page":
            text = "新标签页 %s" % (event.get("url") or "")
            detail["url"] = event.get("url")
        elif kind == "page_error":
            text = "页面错误：%s" % (str(event.get("message") or "")[:120])
            detail["message"] = event.get("message")
        elif kind == "retry":
            text = "重试：%s" % (event.get("reason") or "")
        elif kind == "task_ready":
            text = "浏览器就绪（%s）" % ("headless" if event.get("headless") else "headed")
        elif kind == "task_end":
            text = "任务结束：%s" % (event.get("outcome") or "")
        elif kind == "task_start":
            text = "任务开始"
        else:
            return None
        return {
            "seq": 0,
            "wsId": ws_id,
            "at": event.get("ts") or now_iso(),
            "level": level,
            "kind": kind,
            "text": text,
            "detail": detail,
        }

    def counters(self, ws_id: str) -> Dict[str, Any]:
        record = self.get(ws_id) or {}
        evidence_dir = record.get("evidenceDir")
        if not evidence_dir:
            return {}
        summary = read_json(os.path.join(evidence_dir, "summary.json"), None)
        if summary and isinstance(summary.get("counters"), dict):
            return summary["counters"]
        return {}
