"""Authorization / network status for the workspace page.

Three facts are shown and none of them are decided here:

* domain access  - decided by K06's ``hostPolicy`` (bridge ``probeHost``)
* upload access  - decided by K06's ``assertPathInside(uploadRoots)``
* network limits - decided by K06's proxy + Playwright routing

S05 only reports those decisions and records a user's *request*. A request
never widens a gate: if the effective policy denies a host, the request is
stored as ``denied`` and the workspace keeps its current policy.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .errors import ErrorCode, WorkspaceError
from .util import is_inside, now_iso

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "0:0:0:0:0:0:0:1"}


def _offline_decision(config, url: str) -> Dict[str, Any]:
    """Conservative mirror used only when the bridge is not running.

    It answers the same question as K06's ``hostPolicy`` for the cases the UI
    needs (display + request recording). Enforcement still happens in K06.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return {"allowed": False, "reason": "URL 无法解析"}
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if not host:
        return {"allowed": False, "reason": "empty host"}
    for allowed in config.allowed_hosts:
        allowed = allowed.lower()
        if host == allowed or host.endswith("." + allowed):
            return {"allowed": True, "reason": "explicit allowlist", "host": host}
    if host in LOOPBACK_HOSTS:
        if not config.allow_loopback:
            return {"allowed": False, "reason": "loopback access disabled", "host": host}
        ports = config.loopback_ports
        if ports and port not in ports:
            return {"allowed": False, "reason": "loopback port %s not allowlisted" % port, "host": host}
        return {"allowed": True, "reason": "loopback", "host": host}
    if config.network_policy == "local_only":
        return {"allowed": False, "reason": "network policy local_only", "host": host}
    if config.network_policy == "allow_all":
        return {"allowed": True, "reason": "network policy allow_all", "host": host}
    return {"allowed": None, "reason": "由 K06 sensitive_blocklist 判定", "host": host}


def _checks(config, policy: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {
            "name": "网络出口策略",
            "ok": config.network_policy == "local_only",
            "detail": config.network_policy,
        },
        {
            "name": "回环端口白名单",
            "ok": bool(config.loopback_ports) and config.allow_loopback,
            "detail": ",".join(str(p) for p in config.loopback_ports) or "未限制",
        },
        {
            "name": "私网地址",
            "ok": not config.allow_private_network,
            "detail": "允许" if config.allow_private_network else "拒绝",
        },
        {
            "name": "公网主机放行",
            "ok": not config.allowed_hosts,
            "detail": "无显式放行" if not config.allowed_hosts else ",".join(config.allowed_hosts),
        },
        {
            "name": "上传目录白名单",
            "ok": True,
            "detail": "%d 个授权根" % len(policy.get("upload", {}).get("roots") or []),
        },
        {
            "name": "用户日常浏览器 profile",
            "ok": True,
            "detail": "未使用（隔离 profile）",
        },
    ]


def _events_policy(record: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild the authorization card from evidence after the browser closed."""
    evidence = record.get("evidenceDir") or ""
    events: List[Dict[str, Any]] = []
    path = os.path.join(evidence, "events.jsonl")
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except ValueError:
                    continue
    visits, blocked, downloads, uploads = [], [], [], []
    for event in events:
        kind = event.get("type")
        if kind == "navigation":
            host = ""
            try:
                host = urlparse(event.get("url") or "").hostname or ""
            except ValueError:
                host = ""
            visits.append({"at": event.get("ts"), "host": host, "url": event.get("url")})
        elif kind == "policy_block":
            blocked.append({"at": event.get("ts"), "kind": event.get("kind"), "host": event.get("host"),
                            "reason": event.get("reason"), "url": event.get("url")})
        elif kind == "download_saved":
            downloads.append({"at": event.get("ts"), "path": event.get("path"),
                              "bytes": event.get("bytes"), "sha256": event.get("sha256")})
        elif kind == "operation" and event.get("op") == "upload" and event.get("status") == "ok":
            uploads.append({"at": event.get("ts"), "summary": event.get("summary") or ""})
    return {
        "domains": {"visited": list(dict.fromkeys(v["host"] for v in visits if v["host"])),
                    "blocked": blocked[-20:], "blockedCount": len(blocked)},
        "upload": {"accepted": uploads[-10:], "acceptedCount": len(uploads)},
        "download": {"saved": downloads[-10:]},
        "network": {},
        "source": "evidence",
    }


def snapshot(manager, ws_id: str) -> Dict[str, Any]:
    """Assemble the authorization card for one workspace."""
    config = manager.config
    record = manager.store.get(ws_id) or {}
    live = manager.has_bridge(ws_id)
    policy: Dict[str, Any]
    source = "config"
    if live:
        try:
            policy = manager.bridge(ws_id).request("policy", {"taskId": ws_id}, timeout=15)
            source = "bridge"
        except WorkspaceError:
            policy = _events_policy(record)
            source = "evidence"
    else:
        policy = _events_policy(record)
        source = "evidence" if policy.get("domains", {}).get("visited") else "config"
    network = policy.get("network") or {}
    domains = policy.get("domains") or {}
    upload = policy.get("upload") or {}
    download = policy.get("download") or {}
    roots = upload.get("roots") or [os.path.join(config.browser_home(ws_id), "uploads")]
    merged = {
        "network": {
            "policy": network.get("policy") or config.network_policy,
            "allowLoopback": network.get("allowLoopback", config.allow_loopback),
            "loopbackPorts": network.get("loopbackPorts", config.loopback_ports),
            "allowPrivateNetwork": network.get("allowPrivateNetwork", config.allow_private_network),
            "resolveGuard": network.get("resolveGuard", config.resolve_guard),
            "allowedHosts": network.get("allowedHosts", config.allowed_hosts),
            "note": network.get("note") or "",
        },
        "domains": {
            "visited": domains.get("visited") or [],
            "blocked": domains.get("blocked") or [],
            "blockedCount": domains.get("blockedCount") or 0,
        },
        "upload": {
            "roots": roots,
            "accepted": upload.get("accepted") or [],
            "acceptedCount": upload.get("acceptedCount") or 0,
            "note": upload.get("note") or "上传只接受授权根内的文件",
        },
        "download": {
            "root": download.get("root") or os.path.join(config.browser_home(ws_id), "downloads"),
            "saved": download.get("saved") or [],
        },
    }
    merged["requests"] = record.get("domainRequests") or []
    merged["checks"] = _checks(config, merged)
    merged["source"] = source
    merged["wsId"] = ws_id
    return merged


def probe(manager, ws_id: str, url: str) -> Dict[str, Any]:
    record = manager.store.get(ws_id)
    if not record:
        raise WorkspaceError(ErrorCode.TASK_NOT_FOUND, "工作空间不存在: %s" % ws_id)
    if manager.has_bridge(ws_id):
        return manager.bridge(ws_id).request("probeHost", {"url": url}, timeout=10)
    decision = _offline_decision(manager.config, url)
    return {"ok": True, "url": url, "host": decision.get("host"), "allowed": decision.get("allowed"),
            "reason": decision.get("reason"), "source": "offline-mirror"}


def request_domain(manager, ws_id: str, url: str, purpose: str = "") -> Dict[str, Any]:
    """Record a user's request; never widens the effective policy."""
    record = manager.store.get(ws_id)
    if not record:
        raise WorkspaceError(ErrorCode.TASK_NOT_FOUND, "工作空间不存在: %s" % ws_id)
    decision = probe(manager, ws_id, url)
    entry = {
        "at": now_iso(),
        "url": url,
        "host": decision.get("host"),
        "purpose": (purpose or "")[:200],
        "status": "allowed" if decision.get("allowed") else ("denied" if decision.get("allowed") is False else "review"),
        "reason": decision.get("reason"),
        "enforcedBy": "K06 hostPolicy",
    }
    requests = list(record.get("domainRequests") or [])
    requests.append(entry)
    manager.store.update(ws_id, domainRequests=requests[-30:])
    return {"ok": True, "request": entry, "policyChanged": False,
            "note": "S05 只记录请求，不修改域名门禁；放行需要 K06 配置层显式变更"}


def check_upload_path(manager, ws_id: str, file_path: str) -> Dict[str, Any]:
    roots = [os.path.join(manager.config.browser_home(ws_id), "uploads")]
    absolute = os.path.abspath(file_path)
    inside = [root for root in roots if is_inside(absolute, root)]
    exists = os.path.isfile(absolute)
    return {
        "path": absolute,
        "exists": exists,
        "allowed": bool(inside and exists),
        "root": inside[0] if inside else None,
        "roots": roots,
        "code": None if (inside and exists) else ErrorCode.PATH_NOT_AUTHORIZED,
    }


def status_line(policy: Dict[str, Any]) -> str:
    network = policy.get("network") or {}
    domains = policy.get("domains") or {}
    return "%s · 拦截 %d 次 · 访问 %d 个域" % (
        network.get("policy") or "unknown",
        domains.get("blockedCount") or 0,
        len(domains.get("visited") or []),
    )
