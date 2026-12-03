"""Workspace lifecycle orchestration.

One workspace == one project/task scope == one isolated profile == one K06
home == one bridge process. Nothing here attaches to, reads from or closes the
user's own browser.
"""
from __future__ import annotations

import json
import os
import random
import string
import threading
import time
from typing import Any, Dict, List, Optional

from . import monitors as monitors_mod
from . import policy as policy_mod
from . import profiles as profiles_mod
from .archive import Archive
from .bridge import Bridge
from .errors import ErrorCode, WorkspaceError
from .store import Store
from .util import now_iso, read_json, relative_safe, safe_name

LIVE_STATES = ("starting", "running", "paused")
# K06 calls an open task "active"; the workspace registry says "running".
_K06_STATE_MAP = {"active": "running", "stopped": "stopped", "new": "starting", "failed": "failed"}


def _new_ws_id() -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    suffix = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(4))
    return "ws-%s-%s" % (stamp, suffix)


class WorkspaceManager(object):
    def __init__(self, config):
        self.config = config.ensure()
        self.store = Store(config)
        self.archive = Archive(config)
        self._bridges: Dict[str, Bridge] = {}
        self._lock = threading.RLock()
        self._monitor_cache: Dict[str, Any] = {"at": 0.0, "value": None}
        self._stop = threading.Event()

    # -- probes -------------------------------------------------------------
    def monitors(self, refresh: bool = False) -> Dict[str, Any]:
        now = time.time()
        if not refresh and self._monitor_cache["value"] and now - self._monitor_cache["at"] < 30:
            return self._monitor_cache["value"]
        override = os.environ.get("AGENTHUB_BROWSER_MONITORS_OVERRIDE")
        value = monitors_mod.probe(override)
        # A busy machine occasionally loses the PowerShell probe; retry before
        # concluding there is only one screen.
        for _attempt in range(2):
            if value.get("ok") and value.get("monitors"):
                break
            time.sleep(1.0)
            value = monitors_mod.probe(override)
        self._monitor_cache["value"] = value
        self._monitor_cache["at"] = now
        return value

    def monitor_override(self) -> str:
        return json.dumps(self.monitors()["monitors"], ensure_ascii=False)

    def default_monitor(self) -> Optional[Dict[str, Any]]:
        info = self.monitors()
        return monitors_mod.choose(info["monitors"], self.config.display_prefer)

    # -- bridge access ------------------------------------------------------
    def has_bridge(self, ws_id: str) -> bool:
        bridge = self._bridges.get(ws_id)
        return bool(bridge and bridge.alive())

    def bridge(self, ws_id: str) -> Bridge:
        bridge = self._bridges.get(ws_id)
        if bridge is None or not bridge.alive():
            raise WorkspaceError(ErrorCode.BRIDGE_DOWN, "工作空间的浏览器桥接未运行",
                                 details={"wsId": ws_id},
                                 hint="该工作空间可能已取消或关闭；重新打开会创建新的桥接")
        return bridge

    # -- lifecycle ----------------------------------------------------------
    def open_workspace(self, project: str, task_id: Optional[str] = None, mode: str = "headed",
                       url: Optional[str] = None, display: Any = "auto",
                       profile_scope: Optional[str] = None, monitor_index: Optional[int] = None,
                       viewport: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
        project = safe_name(project or "default", "project", 48)
        headless = str(mode).lower() == "headless"
        if str(mode).lower() not in ("headless", "headed"):
            raise WorkspaceError(ErrorCode.INVALID_INPUT, "mode 只能是 headed 或 headless: %s" % mode)
        with self._lock:
            if self.store.live_count() >= self.config.max_workspaces:
                raise WorkspaceError(ErrorCode.WS_LIMIT,
                                     "活动工作空间已达上限 %d" % self.config.max_workspaces,
                                     hint="先暂停/关闭一个工作空间")
            ws_id = task_id or _new_ws_id()
            if not ws_id or not ws_id[0].isalnum() or len(ws_id) > 64:
                raise WorkspaceError(ErrorCode.INVALID_INPUT, "taskId 仅允许字母数字和 ._-，且不超过 64 字符: %s" % ws_id)
            if self.store.get(ws_id):
                raise WorkspaceError(ErrorCode.WS_EXISTS, "工作空间已存在: %s" % ws_id)

            profile = profiles_mod.profile_dir(self.config, ws_id, project, ws_id, profile_scope)
            for other in self.store.all():
                if other.get("state") in LIVE_STATES and other.get("wsId") != ws_id:
                    if os.path.normcase((other.get("profile") or {}).get("dir") or "") == \
                            os.path.normcase(profile["dir"]):
                        raise WorkspaceError(
                            ErrorCode.WS_EXISTS,
                            "profile %s 已被活动工作空间 %s 占用" % (profile["name"], other.get("wsId")),
                            hint="同一工程 profile 一次只能由一个工作空间持有；改用 task 粒度或先关闭对方",
                        )

            record = {
                "wsId": ws_id,
                "project": project,
                "taskId": ws_id,
                "headless": headless,
                "mode": "headless" if headless else "headed",
                "profile": profile,
                "createdAt": now_iso(),
                "state": "starting",
                "paused": False,
                "url": None,
                "title": None,
                "bridgePid": None,
                "bridgeLog": os.path.join(self.config.logs_dir, "%s.bridge.log" % ws_id),
                "browserHome": self.config.browser_home(ws_id),
                "evidenceDir": None,
                "downloadDir": None,
                "uploadRoot": os.path.join(self.config.browser_home(ws_id), "uploads"),
                "display": None,
                "counters": {},
                "domainRequests": [],
                "uiShots": [],
            }
            self.store.put(record)

            bridge = Bridge(self.config, ws_id, project, profile["name"], profile["scope"], headless,
                            record["bridgeLog"],
                            extra_env={"AGENTHUB_BROWSER_MONITORS_OVERRIDE": self.monitor_override()})
            try:
                bridge.start()
                self._bridges[ws_id] = bridge
                started = bridge.request("open", {
                    "taskId": ws_id,
                    "url": url,
                    "headless": headless,
                    "dialogPolicy": "accept",
                    "viewport": viewport or {
                        "width": self.config.viewport_width,
                        "height": self.config.viewport_height,
                    },
                }, timeout=60)
            except WorkspaceError:
                self._bridges.pop(ws_id, None)
                bridge.close(graceful=False)
                self.store.update(ws_id, state="failed", lastError="浏览器启动失败")
                raise

            state = bridge.request("state", {"taskId": ws_id}, timeout=20)
            self.store.update(
                ws_id,
                state="paused" if state.get("paused") else "running",
                bridgePid=bridge.pid,
                url=state.get("url"),
                title=state.get("title"),
                evidenceDir=state.get("evidenceDir"),
                downloadDir=os.path.join(self.config.browser_home(ws_id), "downloads", ws_id),
                counters=state.get("counters") or {},
            )
            if not headless:
                chosen_index = monitor_index
                if chosen_index is None and display != "none":
                    monitor = self.default_monitor()
                    chosen_index = monitor["index"] if monitor else None
                if chosen_index is not None:
                    self.place(ws_id, chosen_index)
            self.store.ingest(ws_id, (self.store.get(ws_id) or {}).get("evidenceDir") or "")
            return self.snapshot(ws_id)

    def snapshot(self, ws_id: str) -> Dict[str, Any]:
        record = self.store.get(ws_id) or {}
        if not record:
            raise WorkspaceError(ErrorCode.TASK_NOT_FOUND, "工作空间不存在: %s" % ws_id)
        evidence = record.get("evidenceDir")
        if evidence:
            self.store.ingest(ws_id, evidence)
        payload: Dict[str, Any] = {
            "wsId": ws_id,
            "project": record.get("project"),
            "taskId": record.get("taskId"),
            "mode": record.get("mode"),
            "headless": record.get("headless"),
            "state": record.get("state"),
            "paused": bool(record.get("paused")),
            "profile": record.get("profile"),
            "display": record.get("display"),
            "url": record.get("url"),
            "title": record.get("title"),
            "tabs": [],
            "tabCount": 0,
            "counters": record.get("counters") or {},
            "createdAt": record.get("createdAt"),
            "evidenceDir": evidence,
            "archiveRun": record.get("archiveRun"),
            "lastError": record.get("lastError"),
            "live": self.has_bridge(ws_id),
            "ops": self.store.ops(ws_id)[-12:],
        }
        if self.has_bridge(ws_id):
            try:
                live = self.bridge(ws_id).request("state", {"taskId": ws_id}, timeout=20)
                live_state = _K06_STATE_MAP.get(live.get("state"), live.get("state"))
                if live.get("paused"):
                    live_state = "paused"
                payload.update({
                    "state": record.get("state") if record.get("state") in ("cancelled", "closed") else live_state,
                    "paused": live.get("paused"),
                    "url": live.get("url"),
                    "title": live.get("title"),
                    "tabs": live.get("tabs") or [],
                    "tabCount": live.get("tabCount") or 0,
                    "counters": live.get("counters") or payload["counters"],
                    "activeIndex": live.get("activeIndex"),
                    "lastDialog": live.get("lastDialog"),
                    "evidenceDir": live.get("evidenceDir") or evidence,
                })
                if live.get("placement") and not record.get("display"):
                    payload["display"] = live["placement"]
                    self.store.update(ws_id, display=live["placement"])
                # Only persist when something actually changed; the page polls.
                patch = {}
                for key in ("url", "title"):
                    if record.get(key) != payload.get(key):
                        patch[key] = payload.get(key)
                if (record.get("counters") or {}) != (payload.get("counters") or {}):
                    patch["counters"] = payload.get("counters") or {}
                if patch:
                    self.store.update(ws_id, **patch)
            except WorkspaceError as exc:
                payload["bridgeError"] = exc.to_dict()["error"]
        return payload

    # -- frames / structured payloads --------------------------------------
    def frame(self, ws_id: str, since: Optional[str] = None, quality: Optional[int] = None) -> Dict[str, Any]:
        if not self.has_bridge(ws_id):
            record = self.store.get(ws_id) or {}
            path = os.path.join(self.config.live_dir, ws_id, "frame.jpg")
            return {
                "available": os.path.isfile(path),
                "hash": None, "path": path if os.path.isfile(path) else None,
                "servedBy": "disk", "archived": True,
                "note": record.get("state"),
            }
        result = self.bridge(ws_id).request("frame", {"taskId": ws_id, "sinceHash": since,
                                                     "quality": quality or 68}, timeout=25)
        if result.get("hash"):
            self.store.update(ws_id, lastFrameHash=result["hash"], lastFrameAt=result.get("at"))
        return result

    def dom(self, ws_id: str, max_nodes: int = 300, include_outline: bool = False,
            since_hash: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        result = self.bridge(ws_id).request("dom", {
            "taskId": ws_id, "maxNodes": max_nodes, "includeOutline": include_outline,
            "sinceHash": since_hash, "force": force,
        }, timeout=40)
        self.store.ingest(ws_id, (self.store.get(ws_id) or {}).get("evidenceDir") or "")
        return result

    def ax(self, ws_id: str, max_nodes: int = 400, since_hash: Optional[str] = None,
           force: bool = False) -> Dict[str, Any]:
        result = self.bridge(ws_id).request("ax", {
            "taskId": ws_id, "maxNodes": max_nodes, "sinceHash": since_hash, "force": force,
        }, timeout=40)
        self.store.ingest(ws_id, (self.store.get(ws_id) or {}).get("evidenceDir") or "")
        return result

    def fetch_raw(self, ws_id: str, raw_id: str, offset: int = 0, limit: int = 4000) -> Dict[str, Any]:
        if not raw_id or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789-" for ch in raw_id.lower()):
            raise WorkspaceError(ErrorCode.INVALID_INPUT, "rawId 非法: %s" % raw_id)
        directory = self.config.payload_dir(ws_id)
        path = relative_safe(directory, "%s.json" % raw_id)
        if not path or not os.path.isfile(path):
            raise WorkspaceError(ErrorCode.INVALID_INPUT, "rawId 不存在或已过期: %s" % raw_id)
        document = read_json(path, {}) or {}
        text = str(document.get("payload"))
        start = max(0, int(offset or 0))
        take = min(12000, max(200, int(limit or 4000)))
        return {
            "wsId": ws_id, "rawId": raw_id, "op": document.get("op"),
            "hash": document.get("hash"), "at": document.get("at"),
            "totalChars": len(text), "offset": start, "limit": take,
            "text": text[start:start + take], "truncated": start + take < len(text),
        }

    # -- control ------------------------------------------------------------
    def pause(self, ws_id: str, reason: str = "user") -> Dict[str, Any]:
        result = self.bridge(ws_id).request("pause", {"taskId": ws_id}, timeout=15)
        self.store.update(ws_id, state="paused", paused=True, pausedAt=now_iso(), pauseReason=reason)
        self.store.ingest(ws_id, (self.store.get(ws_id) or {}).get("evidenceDir") or "")
        return result

    def resume(self, ws_id: str) -> Dict[str, Any]:
        result = self.bridge(ws_id).request("resume", {"taskId": ws_id}, timeout=15)
        self.store.update(ws_id, state="running", paused=False, resumedAt=now_iso())
        self.store.ingest(ws_id, (self.store.get(ws_id) or {}).get("evidenceDir") or "")
        return result

    def cancel(self, ws_id: str, archive: bool = True) -> Dict[str, Any]:
        record = self.store.get(ws_id)
        if not record:
            raise WorkspaceError(ErrorCode.TASK_NOT_FOUND, "工作空间不存在: %s" % ws_id)
        stopped = None
        if self.has_bridge(ws_id):
            try:
                stopped = self.bridge(ws_id).request("cancel", {"taskId": ws_id}, timeout=30)
            except WorkspaceError as exc:
                stopped = {"ok": False, "error": exc.to_dict()["error"]}
        self.store.update(ws_id, state="cancelled", paused=False, cancelledAt=now_iso())
        self.store.ingest(ws_id, record.get("evidenceDir") or "")
        if archive:
            self.archive_now(ws_id, outcome="cancelled")
        return {"wsId": ws_id, "state": "cancelled", "stop": stopped}

    def close_workspace(self, ws_id: str, results: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        record = self.store.get(ws_id)
        if not record:
            raise WorkspaceError(ErrorCode.TASK_NOT_FOUND, "工作空间不存在: %s" % ws_id)
        bridge = self._bridges.get(ws_id)
        bridge_result = {"graceful": False}
        if bridge is not None:
            if record.get("state") in ("running", "paused", "starting"):
                try:
                    bridge.request("close", {"taskId": ws_id}, timeout=30)
                except WorkspaceError:
                    pass
            bridge_result = bridge.close(graceful=True)
            self._bridges.pop(ws_id, None)
        self.store.ingest(ws_id, record.get("evidenceDir") or "")
        self.store.update(ws_id, state="closed", paused=False, closedAt=now_iso(),
                          bridgePid=None, browserReleased=bool(bridge_result.get("aliveAfter") is False))
        run = self.archive_now(ws_id, outcome="closed", results=results)
        return {"wsId": ws_id, "state": "closed", "bridge": bridge_result, "archive": run}

    def archive_now(self, ws_id: str, outcome: str = "snapshot",
                    results: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        record = self.store.get(ws_id)
        if not record:
            raise WorkspaceError(ErrorCode.TASK_NOT_FOUND, "工作空间不存在: %s" % ws_id)
        begun = self.archive.begin(ws_id, record)
        directory = begun["dir"]
        copied = self.archive.collect(directory, record)
        if results:
            self.archive.add_results(directory, results)
        manifest = self.archive.finalize(directory, outcome, extra={
            "counters": record.get("counters"),
            "display": record.get("display"),
            "policyRequests": record.get("domainRequests"),
        })
        self.store.update(ws_id, archiveRun=begun["runId"], archiveDir=directory)
        return {"runId": begun["runId"], "dir": directory, "counts": manifest["counts"],
                "bytes": manifest["bytes"], "copied": copied}

    # -- display ------------------------------------------------------------
    def place(self, ws_id: str, monitor_index: int) -> Dict[str, Any]:
        record = self.store.get(ws_id)
        if not record:
            raise WorkspaceError(ErrorCode.TASK_NOT_FOUND, "工作空间不存在: %s" % ws_id)
        if record.get("headless"):
            raise WorkspaceError(ErrorCode.UNSUPPORTED, "headless 工作空间没有可移动的窗口",
                                 hint="以 headed 模式重新打开工作空间")
        monitors = self.monitors()["monitors"]
        if monitor_index >= len(monitors):
            raise WorkspaceError(ErrorCode.DISPLAY_NOT_FOUND,
                                 "显示器索引 %s 不存在（共 %d 个）" % (monitor_index, len(monitors)))
        monitor = monitors[monitor_index]
        result = self.bridge(ws_id).request("place", {
            "taskId": ws_id, "monitorIndex": monitor_index, "margin": self.config.display_margin,
            "width": self.config.task_window_width, "height": self.config.task_window_height,
        }, timeout=30)
        placement = {
            "monitorIndex": monitor_index,
            "device": monitor["device"],
            "requested": result.get("requested"),
            "bounds": result.get("bounds"),
            "placement": result.get("placement"),
            "at": now_iso(),
        }
        self.store.update(ws_id, display=placement)
        self.store.ingest(ws_id, record.get("evidenceDir") or "")
        return placement

    # -- browser actions ----------------------------------------------------
    _PASSTHROUGH = {
        "goto": "navigate", "navigate": "navigate",
        "click": "click", "type": "type", "press": "press", "scroll": "scroll", "wait": "wait",
        "tabs": "tabs", "download": "download", "upload": "upload",
        "screenshot": "screenshot", "evidence": "evidence",
    }

    def action(self, ws_id: str, op: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = dict(args or {})
        args["taskId"] = ws_id
        if op == "pause":
            return self.pause(ws_id)
        if op == "resume":
            return self.resume(ws_id)
        if op == "cancel":
            return self.cancel(ws_id)
        if op == "close":
            return self.close_workspace(ws_id)
        if op == "place":
            return self.place(ws_id, int(args.get("monitorIndex") or 0))
        if op == "archive":
            return self.archive_now(ws_id, outcome="manual")
        if op == "requestDomain":
            return policy_mod.request_domain(self, ws_id, str(args.get("url") or ""),
                                             str(args.get("purpose") or ""))
        if op == "probeHost":
            return policy_mod.probe(self, ws_id, str(args.get("url") or ""))
        if op == "tabSwitch":
            return self._bridge_action(ws_id, "tabs", {"action": "switch", "index": int(args.get("index") or 0)})
        if op == "tabNew":
            return self._bridge_action(ws_id, "tabs", {"action": "new", "url": args.get("url")})
        if op == "tabClose":
            return self._bridge_action(ws_id, "tabs", {"action": "close", "index": args.get("index")})
        bridge_op = self._PASSTHROUGH.get(op)
        if not bridge_op:
            raise WorkspaceError(ErrorCode.INVALID_INPUT, "未知工作空间操作: %s" % op)
        return self._bridge_action(ws_id, bridge_op, args)

    def _bridge_action(self, ws_id: str, bridge_op: str, args: Dict[str, Any]) -> Dict[str, Any]:
        result = self.bridge(ws_id).request(bridge_op, args, timeout=max(30, self.config.op_timeout_ms / 1000.0 + 10))
        self.store.ingest(ws_id, (self.store.get(ws_id) or {}).get("evidenceDir") or "")
        return result

    # -- status -------------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        workspaces = []
        for record in self.store.all():
            try:
                workspaces.append(self.snapshot(record["wsId"]))
            except WorkspaceError:
                workspaces.append(record)
        info = self.monitors()
        active = [w for w in workspaces if w.get("state") in LIVE_STATES]
        return {
            "schema": "s05.workspace.state/1",
            "generatedAt": now_iso(),
            "config": self.config.public(),
            "monitors": info,
            "activeCount": len(active),
            "workspaceCount": len(workspaces),
            "workspaces": workspaces,
        }

    def shutdown(self) -> Dict[str, Any]:
        self._stop.set()
        closed = []
        for ws_id in list(self._bridges.keys()):
            try:
                closed.append(self.close_workspace(ws_id))
            except WorkspaceError as exc:
                closed.append({"wsId": ws_id, "error": exc.to_dict()["error"]})
        return {"closed": closed}
