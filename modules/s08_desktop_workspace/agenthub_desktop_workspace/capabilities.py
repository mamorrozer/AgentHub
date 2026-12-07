"""能力自动检测：主机 / VM / 网络 / TLS pin / bundle / 合成客体。

原则：
- 只读探测：不创建、不启动、不修改任何 VM，不改 VMnet，不读 Guest 私钥；
- 判不出来就说判不出来，绝不把浏览器页面伪装成真实桌面；
- 结论里必须带 ``label``：REAL_GUEST / SIMULATED_GUEST / BROWSER_ONLY。
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import time
from datetime import datetime, timezone

from . import errors
from .paths import S08_ROOT

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _m02(l02_root: str) -> dict:
    path = os.path.join(l02_root, "config", "m02.json")
    if not os.path.isfile(path):
        return {"modes": {}}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {"modes": {}}


def _abs(l02_root: str, value: str | None) -> str:
    if not value:
        return ""
    return value if os.path.isabs(value) else os.path.join(l02_root, value)


def probe_vm(l02_root: str, m02: dict) -> dict:
    """只读：文件存在性 + vmrun 运行列表；不启动、不注册、不修改。"""
    vm_mode = (m02.get("modes") or {}).get("vm-desktop") or {}
    vmx = _abs(l02_root, vm_mode.get("vmx"))
    out = {"vmx": vmx, "vmx_exists": bool(vmx and os.path.isfile(vmx)),
           "vmdk_exists": False, "running": False, "agent_installed": None,
           "memory_mb": None, "source": "files+vmrun"}
    vmdk = os.path.splitext(vmx)[0] + ".vmdk" if vmx else ""
    out["vmdk_exists"] = bool(vmdk and os.path.isfile(vmdk))
    try:
        from l02_bridge import vmctl
        status = vmctl.status()
        out.update({"vmx": status.get("vmx") or vmx,
                    "vmx_exists": bool(status.get("vmx_exists")),
                    "vmdk_exists": bool(status.get("vmdk_exists")),
                    "running": bool(status.get("running")),
                    "agent_installed": bool(status.get("agent_installed")),
                    "memory_mb": ((m02.get("vm") or {}).get("memory_mb")),
                    "source": "l02.vmctl.status"})
    except Exception as exc:  # noqa: BLE001
        out["error"] = type(exc).__name__ + ": " + str(exc)[:80]
    return out


def probe_host_only(ip: str = "192.168.36.1") -> dict:
    """不修改网卡：只验证本机是否真的持有该 host-only 地址。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((ip, 0))
        return {"ip": ip, "assigned": True}
    except OSError as exc:
        return {"ip": ip, "assigned": False, "error": type(exc).__name__}
    finally:
        sock.close()


def probe_tcp(host: str, port: int, timeout: float = 1.2) -> dict:
    started = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, int(port)))
        return {"host": host, "port": int(port), "reachable": True,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1)}
    except OSError as exc:
        return {"host": host, "port": int(port), "reachable": False,
                "latency_ms": None, "error": type(exc).__name__ + ": " + str(exc)[:60]}
    finally:
        sock.close()


def probe_tls(l02_root: str, m02: dict) -> dict:
    vm_mode = (m02.get("modes") or {}).get("vm-desktop") or {}
    pin_path = _abs(l02_root, vm_mode.get("pin_file"))
    out = {"pin_file": pin_path, "pin_file_exists": bool(pin_path and os.path.isfile(pin_path)),
           "pin": "", "pin_fp": "", "reachable": False, "pin_match": False}
    if not out["pin_file_exists"]:
        return out
    try:
        from l02_bridge.tls_channel import _tls_probe, load_pin
        pin = load_pin(pin_path)
        out["pin"] = pin
        out["pin_fp"] = hashlib.sha256(pin.encode("utf-8")).hexdigest()[:16]
        probe = _tls_probe(str(vm_mode.get("host") or "192.168.36.10"),
                           int(vm_mode.get("port") or 8770), pin)
        out.update({"reachable": bool(probe.get("reachable")),
                    "pin_match": bool(probe.get("pin_match")),
                    "spki_sha256": probe.get("spki_sha256", ""),
                    "error": probe.get("error", "")})
    except Exception as exc:  # noqa: BLE001
        out["error"] = type(exc).__name__ + ": " + str(exc)[:100]
    return out


def probe_local_cert(l02_root: str, m02: dict) -> dict:
    """本地证书与 pin 文件是否同源；不读私钥。"""
    vm_mode = (m02.get("modes") or {}).get("vm-desktop") or {}
    cert_path = _abs(l02_root, "deploy/certs/l02-guest.crt")
    pin_path = _abs(l02_root, vm_mode.get("pin_file"))
    out = {"cert": cert_path, "cert_exists": os.path.isfile(cert_path),
           "pin_file_exists": os.path.isfile(pin_path) if pin_path else False,
           "match": None}
    if not (out["cert_exists"] and out["pin_file_exists"]):
        return out
    try:
        from l02_bridge.tls_channel import cert_display, load_pin
        display = cert_display(cert_path)
        pin = load_pin(pin_path)
        out["cert_spki"] = display.get("spki_sha256", "")
        out["cert_not_after"] = display.get("not_after")
        out["match"] = bool(pin) and out["cert_spki"].lower() == str(pin).lower()
    except Exception as exc:  # noqa: BLE001
        out["error"] = type(exc).__name__ + ": " + str(exc)[:100]
    return out


def probe_bundle(l02_root: str, m02: dict) -> dict:
    vm_mode = (m02.get("modes") or {}).get("vm-desktop") or {}
    bundle = _abs(l02_root, vm_mode.get("bundle_dir"))
    out = {"dir": bundle, "exists": bool(bundle and os.path.isdir(bundle)),
           "files": {}}
    for name in ("task.json", "guest.secret", "capabilities.json", "guest_apps.json",
                 "l02-guest.crt", "l02-guest.pin.json", "guest.json"):
        path = os.path.join(bundle, name) if bundle else ""
        out["files"][name] = bool(path and os.path.isfile(path))
    try:
        task_path = os.path.join(bundle, "task.json") if bundle else ""
        if task_path and os.path.isfile(task_path):
            with open(task_path, "r", encoding="utf-8") as handle:
                doc = json.load(handle)
            out["task_id"] = doc.get("task_id")
            out["scopes"] = doc.get("scopes")
            out["expires_at"] = doc.get("expires_at") or doc.get("ttl_until")
    except (OSError, ValueError):
        out["task_id"] = None
    return out


def probe_synthetic(config: dict, l02_root: str) -> dict:
    port = int(((config.get("gateway") or {}).get("synthetic_port")) or 8776)
    workspace = (config.get("gateway") or {}).get("synthetic_workspace") or "s08-guest-01"
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        free = True
    except OSError:
        free = False
    finally:
        sock.close()
    return {"available": bool(os.path.isdir(l02_root)), "port": port,
            "port_free": free, "workspace": workspace,
            "host": "127.0.0.1", "transport": "http",
            "note": "L02 离屏 Canvas 合成客体；dry-run 输入，不接触宿主桌面"}


def probe_browser() -> dict:
    exe = next((p for p in EDGE_CANDIDATES if os.path.exists(p)), "")
    return {"available": bool(exe), "exe": exe,
            "note": "独立应用窗口，承载本工作台 UI，不是客体桌面"}


def probe_image_iso(l02_root: str) -> dict:
    """只读检查合法 ISO 是否就位；绝不下载。

    媒体根只能由 ``AGENTHUB_MEDIA_ROOT`` 显式给出。未配置时返回
    ``NOT_CONFIGURED``，不回退到任何作者机器目录，也不静默使用别的盘符。
    """
    configured = str(os.environ.get("AGENTHUB_MEDIA_ROOT") or "").strip().strip('"')
    candidates = []
    if configured:
        if not os.path.isabs(configured):
            return {"dirs": [], "media_root": configured, "state": "MEDIA_ROOT_RELATIVE",
                    "found": [], "install_iso": [], "ready": False,
                    "note": "AGENTHUB_MEDIA_ROOT 必须是绝对路径"}
        candidates.append(os.path.normpath(configured))
    candidates.append(os.path.join(l02_root, "deploy", "state", "media"))
    found = []
    for folder in candidates:
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            if name.lower().endswith(".iso"):
                path = os.path.join(folder, name)
                found.append({"name": name, "path": path,
                              "gb": round(os.path.getsize(path) / 1073741824, 2)})
    install = [f for f in found if f["gb"] > 1.0]
    if install:
        state = "READY"
    elif configured:
        state = "CONFIGURED_EMPTY"
    else:
        state = "NOT_CONFIGURED"
    return {"dirs": candidates, "media_root": configured, "state": state,
            "found": found, "install_iso": install,
            "ready": bool(install)}


def verdict(probes: dict) -> dict:
    """把探针结果收敛成唯一结论 + 用户可读错误。"""
    vm = probes.get("vm") or {}
    host_only = probes.get("host_only") or {}
    tcp = probes.get("tcp") or {}
    tls = probes.get("tls") or {}
    local_cert = probes.get("local_cert") or {}
    synthetic = probes.get("synthetic") or {}
    browser = probes.get("browser") or {}

    issues: list = []
    if not vm.get("vmx_exists"):
        issues.append(errors.issue("VM_NOT_EXIST").to_dict())
        mode = "simulated_guest" if synthetic.get("available") else "browser_only"
    elif not vm.get("running"):
        issues.append(errors.issue("VM_NOT_STARTED").to_dict())
        mode = "simulated_guest" if synthetic.get("available") else "browser_only"
    elif not host_only.get("assigned"):
        issues.append(errors.issue("NETWORK_DOWN",
                                   detail="宿主未持有 %s；host-only 网络未就绪。"
                                          % host_only.get("ip", "192.168.36.1")
                                   ).to_dict())
        mode = "simulated_guest" if synthetic.get("available") else "browser_only"
    elif not tcp.get("reachable"):
        issues.append(errors.issue("GUEST_AGENT_NOT_INSTALLED",
                                   detail="%s:%s 无应答（%s）。可能是 Agent 未安装、未登录，"
                                          "或被客体防火墙拦截。"
                                          % (tcp.get("host"), tcp.get("port"),
                                             tcp.get("error", "no answer"))
                                   ).to_dict())
        mode = "simulated_guest" if synthetic.get("available") else "browser_only"
    elif local_cert.get("match") is False or (tls.get("reachable") and not tls.get("pin_match")):
        issues.append(errors.issue("CERT_MISMATCH",
                                   detail="证书 SPKI 与 pin 不一致；拒绝建立受信通道。"
                                   ).to_dict())
        mode = "simulated_guest" if synthetic.get("available") else "browser_only"
    elif not tls.get("reachable"):
        issues.append(errors.issue("CERT_MISMATCH",
                                   detail="TCP 可达但 TLS 握手失败（可能证书缺失或端口不是 Guest Agent）。"
                                   ).to_dict())
        mode = "simulated_guest" if synthetic.get("available") else "browser_only"
    else:
        mode = "real_guest"

    label = {"real_guest": "REAL_GUEST", "simulated_guest": "SIMULATED_GUEST",
             "browser_only": "BROWSER_ONLY"}[mode]
    gateway_mode = {"real_guest": "vm-desktop", "simulated_guest": "synthetic",
                    "browser_only": None}[mode]
    return {
        "mode": mode, "label": label, "simulated": mode == "simulated_guest",
        "real": mode == "real_guest", "gateway_mode": gateway_mode,
        "can_connect": gateway_mode is not None,
        "has_browser_fallback": bool(browser.get("available")),
        "errors": issues,
        "checks": {
            "vm": {"vmx_exists": vm.get("vmx_exists"), "running": vm.get("running"),
                   "agent_installed_flag": vm.get("agent_installed")},
            "network": {"host_only_assigned": host_only.get("assigned"),
                        "tcp_reachable": tcp.get("reachable")},
            "tls": {"pin_file": tls.get("pin_file_exists"),
                    "reachable": tls.get("reachable"),
                    "pin_match": tls.get("pin_match")},
            "cert": {"local_pin_match": local_cert.get("match")},
            "synthetic": {"available": synthetic.get("available"),
                          "port_free": synthetic.get("port_free")},
        },
    }


def detect(config: dict | None = None) -> dict:
    from .paths import load_config, roots
    config = config or load_config()
    table = roots(config)
    l02_root = table["l02"]
    m02 = _m02(l02_root)
    vm_mode = (m02.get("modes") or {}).get("vm-desktop") or {}
    host = str(vm_mode.get("host") or "192.168.36.10")
    port = int(vm_mode.get("port") or 8770)
    host_only_ip = str(((m02.get("vm") or {}).get("host_only") or {}).get("host_ip")
                       or "192.168.36.1")

    vm_probe = probe_vm(l02_root, m02)
    host_only_probe = probe_host_only(host_only_ip)
    tcp_probe = probe_tcp(host, port)
    if vm_probe.get("running") and tcp_probe.get("reachable"):
        tls_probe = probe_tls(l02_root, m02)
    else:
        tls_probe = {"pin_file": _abs(l02_root, vm_mode.get("pin_file")),
                     "pin_file_exists": bool(_abs(l02_root, vm_mode.get("pin_file"))),
                     "reachable": False, "pin_match": False, "skipped": True}

    probes = {
        "vm": vm_probe,
        "host_only": host_only_probe,
        "tcp": tcp_probe,
        "tls": tls_probe,
        "local_cert": probe_local_cert(l02_root, m02),
        "bundle": probe_bundle(l02_root, m02),
        "synthetic": probe_synthetic(config, l02_root),
        "browser": probe_browser(),
        "media": probe_image_iso(l02_root),
        "host": {"s08_root": S08_ROOT, "l02_root": l02_root,
                 "l02_present": os.path.isdir(l02_root)},
    }

    result = verdict(probes)
    panel_port = int(((config.get("panel") or {}).get("port")) or 8798)
    result.update({
        "schema": "s08.capability/1", "at": _now(), "probes": probes,
        "browser_entry": {
            "enabled": bool((config.get("browser_entry") or {}).get("enabled", True))
                       and result["mode"] != "real_guest",
            "url": "http://127.0.0.1:%d%s" % (panel_port,
                                             (config.get("browser_entry") or {}).get("path", "/browser")),
            "title": (config.get("browser_entry") or {}).get("title"),
            "note": "浏览器轻量入口没有 Guest Agent，不承载真实桌面，也不接收键鼠注入。",
        },
    })
    return result
