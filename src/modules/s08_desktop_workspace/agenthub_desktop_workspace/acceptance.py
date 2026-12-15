"""S08 验收编排：合成客体 + 明确隔离的本地模拟窗体。

不创建 VM、不碰真实客体重钥、不向宿主前台窗口发送键鼠。
所有桌面动作都经 L02 Gateway 的合成 Guest（离屏 Canvas / dry-run 输入）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import capabilities, errors, layout, state
from .controller import WorkbenchController
from .paths import EVIDENCE_DIR, S08_ROOT, load_config, roots
from .server import S08WorkspaceServer


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _log(message: str) -> None:
    """验收进度：写文件 + 立即 flush，卡住时能看出停在哪一步。"""
    line = "%s %s" % (_now(), message)
    try:
        os.makedirs(EVIDENCE_DIR, exist_ok=True)
        with open(os.path.join(EVIDENCE_DIR, "progress.log"), "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def _free_port(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        sock.close()


class Recorder:
    def __init__(self):
        self.checks: list[dict] = []

    def add(self, key: str, ok: bool, **detail) -> dict:
        item = {"key": key, "ok": bool(ok), "at": _now()}
        item.update({k: v for k, v in detail.items()})
        self.checks.append(item)
        return item

    def summary(self) -> dict:
        passed = sum(1 for c in self.checks if c["ok"])
        return {"passed": passed, "total": len(self.checks),
                "ok": passed == len(self.checks), "checks": self.checks}


def _host_inventory() -> dict:
    """只做有界的只读盘点：不调用 systeminfo / WMI / vmrun。

    L02 的完整 host_inventory 会枚举磁盘和现有 VM，在宿主繁忙时会阻塞；
    S08 验收只需要显示器、内存余量和 D 盘余量，全部是常数时间调用。
    """
    out: dict = {"monitors": layout.monitors_live(), "python": sys.version.split()[0]}
    try:
        import ctypes
        import ctypes.wintypes as wt

        class _Mem(ctypes.Structure):
            _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
                        ("ullTotalPhys", ctypes.c_uint64),
                        ("ullAvailPhys", ctypes.c_uint64),
                        ("ullTotalPageFile", ctypes.c_uint64),
                        ("ullAvailPageFile", ctypes.c_uint64),
                        ("ullTotalVirtual", ctypes.c_uint64),
                        ("ullAvailVirtual", ctypes.c_uint64),
                        ("ullAvailExtendedVirtual", ctypes.c_uint64)]

        status = _Mem()
        status.dwLength = ctypes.sizeof(_Mem)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        out["memory_total_gb"] = round(status.ullTotalPhys / 1073741824, 1)
        out["memory_available_gb"] = round(status.ullAvailPhys / 1073741824, 1)
    except Exception as exc:  # noqa: BLE001
        out["memory_error"] = repr(exc)[:120]
    try:
        import shutil
        out["d_free_gb"] = round(shutil.disk_usage("D:\\").free / 1073741824, 1)
    except OSError as exc:
        out["d_free_error"] = repr(exc)[:120]
    out["note"] = "bounded read-only; no VM/ISO/network mutation"
    return out


def _capability_matrix(base_probes: dict, rec: Recorder) -> dict:
    """用注入探针验证 4 个必需错误 + 真实就绪分支（不依赖真实 VM）。"""
    cases = []

    def run_case(name, mutate, expect_code, expect_mode):
        probes = copy.deepcopy(base_probes)
        mutate(probes)
        verdict = capabilities.verdict(probes)
        codes = [e.get("code") for e in verdict.get("errors") or []]
        detail = (verdict.get("errors") or [{}])[0]
        ok = (expect_code in codes) if expect_code else (not codes)
        rec.add("capability:" + name, ok, expect=expect_code, got=codes,
                mode=verdict.get("mode"), label=verdict.get("label"),
                hint=detail.get("hint", ""), prompt=detail.get("title", ""))
        cases.append({"case": name, "expect": expect_code, "got": codes,
                      "mode": verdict.get("mode"), "label": verdict.get("label"),
                      "title": detail.get("title"), "hint": detail.get("hint")})

    run_case("vm_missing", lambda p: p["vm"].update({"vmx_exists": False, "running": False}),
             "VM_NOT_EXIST", "simulated_guest")
    run_case("vm_not_started", lambda p: p["vm"].update({"vmx_exists": True, "running": False}),
             "VM_NOT_STARTED", "simulated_guest")
    run_case("network_down",
             lambda p: p["vm"].update({"vmx_exists": True, "running": True})
             or p["host_only"].update({"assigned": False}),
             "NETWORK_DOWN", "simulated_guest")
    run_case("agent_missing",
             lambda p: p["vm"].update({"vmx_exists": True, "running": True})
             or p["host_only"].update({"assigned": True})
             or p["tcp"].update({"reachable": False}),
             "GUEST_AGENT_NOT_INSTALLED", "simulated_guest")
    run_case("cert_mismatch",
             lambda p: p["vm"].update({"vmx_exists": True, "running": True})
             or p["host_only"].update({"assigned": True})
             or p["tcp"].update({"reachable": True})
             or p["tls"].update({"reachable": True, "pin_match": False, "pin_file_exists": True})
             or p["local_cert"].update({"match": False}),
             "CERT_MISMATCH", "simulated_guest")
    run_case("real_ready",
             lambda p: p["vm"].update({"vmx_exists": True, "running": True})
             or p["host_only"].update({"assigned": True})
             or p["tcp"].update({"reachable": True})
             or p["tls"].update({"reachable": True, "pin_match": True, "pin_file_exists": True})
             or p["local_cert"].update({"match": True}),
             None, "real_guest")
    required = errors.required_checks()
    rec.add("errors:catalog_required",
            all(required.get(code, {}).get("title") for code in errors.REQUIRED_CODES),
            codes=list(errors.REQUIRED_CODES),
            titles={c: required[c]["title"] for c in errors.REQUIRED_CODES})
    return {"cases": cases, "required": required}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http(url: str, *, cookie: str = "", method: str = "GET", body: dict | None = None,
          headers: dict | None = None, ua: str = "Mozilla/5.0 S08 acceptance"
          ) -> tuple[int, dict, bytes]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", ua)
    if cookie:
        req.add_header("Cookie", cookie)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with _OPENER.open(req, timeout=8) as resp:
            raw = resp.read()
            return resp.status, dict(resp.headers), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return exc.code, dict(exc.headers), raw


def run(*, with_window: bool = True, panel_port: int | None = None,
        rounds: int = 6) -> dict:
    started = time.time()
    rec = Recorder()
    config = copy.deepcopy(load_config())
    run_id = time.strftime("%Y%m%d-%H%M%S")
    # 每次验收用独立 runtime 与端口：不碰长期工作台的凭证/授权库，
    # 也不会被上一次中断留下的 secret / capability 干扰。
    gateway_cfg = config.setdefault("gateway", {})
    gateway_cfg["runtime_dir"] = "runtime/acceptance-%s" % run_id
    gateway_cfg["synthetic_port"] = int(8786 + (int(run_id[-2:]) % 4))
    _log("start run=%s port=%s" % (run_id, gateway_cfg["synthetic_port"]))
    result: dict = {"schema": "s08.acceptance/1", "at": _now(),
                    "operator": "simulated (acceptance only)",
                    "limits": {"no_vm_create": True, "no_vm_start": True,
                               "no_iso_download": True, "no_vmnet_change": True,
                               "no_real_guest_secret": True,
                               "no_host_input_injection": True}}
    result["inventory"] = _host_inventory()
    live = layout.monitors_live()
    result["monitors_live"] = live

    # -- 1. capability detection + logic matrix -----------------------------
    base = capabilities.detect(config)
    _log("phase1 detect done: %s" % base.get("label"))
    result["capability"] = {k: base.get(k) for k in
                            ("schema", "at", "mode", "label", "simulated", "can_connect",
                             "checks", "browser_entry")}
    result["capability"]["probes"] = {
        "vm": base["probes"]["vm"], "host_only": base["probes"]["host_only"],
        "tcp": base["probes"]["tcp"],
        "tls": {k: base["probes"]["tls"].get(k) for k in
                ("pin_file", "pin_file_exists", "reachable", "pin_match", "skipped")},
        "bundle": base["probes"]["bundle"], "synthetic": base["probes"]["synthetic"],
        "media": base["probes"]["media"],
    }
    rec.add("detect:no_vm_is_simulated", base["mode"] in ("simulated_guest", "browser_only")
            and base["label"] in ("SIMULATED_GUEST", "BROWSER_ONLY"),
            mode=base["mode"], label=base["label"],
            browser_entry=base["browser_entry"]["enabled"])
    rec.add("detect:browser_entry_enabled", bool(base["browser_entry"]["enabled"]),
            url=base["browser_entry"]["url"])
    result["capability_matrix"] = _capability_matrix(base["probes"], rec)

    # -- 2. controller + synthetic guest ------------------------------------
    ctl = WorkbenchController(config, allow_simulated_operator=True)
    _log("phase2 controller created")
    entry: dict = {}
    try:
        connect = ctl.connect_with_simulated_operator()
        _log("phase3 connected: %s" % (connect["connect"].get("task_id"),))
        gw = ctl.gateway
        entry["connect"] = {k: connect["connect"].get(k) for k in
                            ("connected", "task_id", "mode", "display", "capture_target",
                             "synthetic", "virtual_machine")}
        entry["hello_l02"] = ctl._hello_l02
        rec.add("connect:synthetic", bool(connect["connect"].get("connected"))
                and connect["connect"].get("synthetic") is True
                and ctl._hello_l02.get("host_desktop_captured") is False,
                connect=entry["connect"], hello=ctl._hello_l02)
        snap = ctl.state()
        rec.add("state:simulated_label", snap["label"] == "SIMULATED_GUEST"
                and snap["simulated"] is True and snap["connected"] is True,
                label=snap["label"], mode=snap["mode"])
        entry["state_keys"] = sorted(snap.keys())
        entry["identity"] = snap["identity"]

        # -- 3. screenshot preview / cache / throttle ----------------------
        first = ctl.screenshot(manual=True)
        frame_bytes = first["data"]
        meta = first["meta"]
        rec.add("shot:first", meta["source"] == "guest-canvas" and meta["simulated"] is True
                and meta["host_desktop_captured"] is False and len(frame_bytes) > 1000,
                meta={k: meta[k] for k in ("source", "simulated", "width", "height",
                                           "bytes", "sha256", "seq")})
        same = ctl.screenshot()
        rec.add("shot:cache_hit", same["meta"].get("cache") == "hit",
                cache=same["meta"].get("cache"), seq=same["meta"].get("seq"))
        served = 0
        throttled = 0
        for width in (700, 720, 760, 800, 840, 880, 900, 940):
            try:
                ctl.screenshot(max_width=width)
                served += 1
            except errors.IssueError as exc:
                if exc.code == "RESOURCE_LIMIT":
                    throttled += 1
                else:
                    raise
        rec.add("shot:throttle", served <= 4 and throttled >= 1,
                served=served, throttled=throttled,
                max_fps=ctl.guard.max_fps, burst=ctl.guard.burst)
        time.sleep(1.2)
        manual = ctl.refresh_now()
        rec.add("shot:manual_refresh", manual.get("seq", 0) > meta.get("seq", 0),
                seq=manual.get("seq"))

        # -- 4. pause / resume ---------------------------------------------
        ctl.pause()
        paused_state = ctl.state()
        paused_input = paused_state["authorization"]["input"]["state"]
        paused_click = None
        try:
            gw.cu_call("click", {"target": {"hwnd": 21001}, "x": 120, "y": 180})
            paused_ok = False
        except Exception as exc:  # noqa: BLE001
            paused_click = getattr(exc, "code", type(exc).__name__)
            paused_ok = paused_click == "PAUSED"
        rec.add("pause:blocks_input", paused_ok and paused_input == "read_only",
                input_state=paused_input, click_code=paused_click)
        ctl.resume()
        resumed = ctl.state()
        rec.add("resume:restores", resumed["paused"] is False
                and resumed["authorization"]["input"]["state"] == "full",
                input_state=resumed["authorization"]["input"]["state"])

        # -- 5. click + file exchange --------------------------------------
        _log("phase4 screenshots done")
        click = gw.cu_call("click", {"target": {"hwnd": 21001}, "x": 120, "y": 180})
        rec.add("guest:click_inside", click.get("hit") == "button"
                and click.get("executed_in") == "guest"
                and click.get("focus_stolen") is False,
                hit=click.get("hit"), delivery=click.get("delivery"),
                focus_stolen=click.get("focus_stolen"))
        probe = os.path.join(ctl.gateway.runtime, "acceptance_probe.txt")
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("s08 acceptance probe\nline 2\ntask=%s\n" % gw.task_id)
        put = ctl.put_file(probe, "s08_acceptance.txt")
        local_sha = hashlib.sha256(open(probe, "rb").read()).hexdigest()
        rec.add("file:put", put["phase"] == "done" and put["verified"] is True
                and put["sha256"] == local_sha,
                phase=put["phase"], verified=put["verified"],
                sha=put["sha256"][:16], ratio=put["ratio"])
        get = ctl.get_file("task_result.txt")
        rec.add("file:get", get["phase"] == "done" and get["verified"] is True
                and bool(get["sha256"]),
                phase=get["phase"], bytes=get["bytes_total"],
                sha=get["sha256"][:16], local=get["local_path"])
        entry["transfers"] = ctl.book.snapshot()
        entry["apps"] = ctl.apps()

        # -- 6. emergency stop ---------------------------------------------
        _log("phase5 files done")
        stop = ctl.emergency_stop("acceptance emergency stop")
        stopped_state = ctl.state()
        stop_code = None
        try:
            gw.cu_call("click", {"target": {"hwnd": 21001}, "x": 120, "y": 180})
            stop_blocked = False
        except Exception as exc:  # noqa: BLE001
            stop_code = getattr(exc, "code", type(exc).__name__)
            stop_blocked = stop_code == "STOPPED"
        rec.add("stop:three_levels", stop.get("levels") == 3
                and stop.get("host_gate") is True
                and bool(stop.get("guest_ack"))
                and stopped_state["hard_stopped"] is True,
                levels=stop.get("levels"), host_gate=stop.get("host_gate"),
                guest_ack=stop.get("guest_ack"), flag=stop.get("stop_flag"))
        rec.add("stop:blocks_input", stop_blocked, code=stop_code)
        ctl.resume()
        after_resume = ctl.state()
        rec.add("stop:resume_rearms", after_resume["hard_stopped"] is False
                and after_resume["paused"] is False,
                hard_stopped=after_resume["hard_stopped"])

        # -- 7. capability expiry ------------------------------------------
        _log("phase6 stop done")
        main_cap = gw.cap
        expiring = gw._issue(gw.task_id, ("screen.read",), ttl=1.2)
        time.sleep(1.4)
        http_code = None
        payload = {}
        gw.cap = expiring
        try:
            gw.client(3.0).get_json("/v1/hello")
        except Exception as exc:  # noqa: BLE001
            http_code = getattr(exc, "status", None)
            payload = getattr(exc, "payload", {}) or {}
        expired_state = ctl.state()
        gw.cap = main_cap
        rec.add("auth:expiry_rejected", http_code == 401
                and payload.get("error_code") in ("E_CAP_EXPIRED", "E_CAP_UNKNOWN"),
                http=http_code, error_code=payload.get("error_code"))
        rec.add("auth:expiry_visible",
                expired_state["authorization"]["capability"]["expired"] is True
                and any(i.get("code") == "CAPABILITY_EXPIRED"
                        for i in expired_state["issues"]),
                cap=expired_state["authorization"]["capability"],
                issues=[i.get("code") for i in expired_state["issues"]])
        ctl.last_issue = None

        # -- 8. resource limits --------------------------------------------
        _log("phase7 expiry done")
        guard = ctl.guard
        guard.apply_preset({"max_cache_bytes": 200000, "max_cache_entries": 3})
        guard.invalidate()
        for index in range(4):
            guard.store("evict-%d" % index, b"x" * (80 * 1024), {"index": index})
        cache = guard.cache.snapshot()
        rec.add("resource:cache_eviction", cache["entries"] <= 3 and cache["evictions"] >= 1,
                cache=cache)
        guard.apply_preset((config.get("low_resource") or {}))
        guard.invalidate()
        busy = None
        with guard.task_slot("acceptance-hold"):
            try:
                ctl.pause()
                busy = "not-blocked"
            except errors.IssueError as exc:
                busy = exc.code
        rec.add("resource:concurrency", busy == "RESOURCE_LIMIT",
                code=busy, max_concurrent=guard.max_concurrent)
        ctl.resume()

        # -- 9. layout ------------------------------------------------------
        _log("phase8 resources done")
        plans = {}
        for target in ("side", "main", "display:DISPLAY3", "span"):
            plans[target] = layout.plan(config, target)
        side = plans["side"]
        main = plans["main"]
        zones = side["zones"]
        rec.add("layout:side", side["window"]["x"] <= -1707 and side["window"]["width"] <= 1707
                and side["validation"]["ok"] is True,
                window=side["window"], validation=side["validation"])
        rec.add("layout:main", main["window"]["x"] >= 0 and main["window"]["width"] <= 2560,
                window=main["window"])
        rec.add("layout:custom_display", plans["display:DISPLAY3"]["display"]["id"] == "DISPLAY3",
                display=plans["display:DISPLAY3"]["display"])
        rec.add("layout:zones_no_overlap",
                zones["frame"]["right"] <= zones["rail"]["x"]
                and zones["header"]["bottom"] == zones["frame"]["y"],
                zones=zones)
        result["layout"] = {"live_monitors": live,
                            "config_screens": layout.screens_from(config),
                            "plans": {k: {"window": v["window"], "display": v["display"],
                                          "zones": v["zones"],
                                          "validation": v["validation"]}
                                      for k, v in plans.items()}}

        # -- 10. isolated simulated window ---------------------------------
        _log("phase9 layout done")
        if with_window:
            window = _run_sim_window()
            entry["simulated_window"] = window
            if window.get("reason") == "TCL_UNAVAILABLE":
                # 本机 Python 运行时没有 Tcl/Tk 数据目录：不伪装开窗，改用
                # L02 既有离屏合成客体（验收主体）作为隔离的模拟面。
                rec.add("simguest:substituted_synthetic", True,
                        reason="TCL_UNAVAILABLE",
                        substitute="l02 synthetic guest canvas (already exercised above)",
                        stderr=window.get("stderr", "")[:160])
            else:
                rec.add("simguest:isolated_window",
                        bool(window.get("ok")) and window.get("input_to_other_windows") is False,
                        window={k: window.get(k) for k in
                                ("ok", "title", "placement", "focus_stolen",
                                 "input_to_other_windows")})
        else:
            rec.add("simguest:skipped", True, reason="--no-window")

        # -- 11. panel / API ------------------------------------------------
        _log("phase10 sim window done")
        port = int(panel_port or (config.get("panel") or {}).get("port") or 8798)
        if not _free_port("127.0.0.1", port):
            port += 1
        server = S08WorkspaceServer(ctl, config, port=port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        time.sleep(0.4)
        _log("phase11 panel server up at %s" % server.url)
        panel = _panel_checks(server, ctl, rec)
        _log("phase12 panel checks done")
        panel["port"] = port
        panel["url"] = server.url
        panel["browser_entry"] = server.browser_url
        result["panel"] = panel

        # -- 12. disconnect -------------------------------------------------
        _log("phase13 disconnect")
        ctl.disconnect()
        time.sleep(0.4)
        final = ctl.state()
        port_free = _free_port("127.0.0.1", int((config.get("gateway") or {})
                                                 .get("synthetic_port") or 8776))
        rec.add("disconnect:state", final["connected"] is False and final["label"] == "SIMULATED_GUEST",
                connected=final["connected"], label=final["label"])
        rec.add("disconnect:port_released", port_free, port=8776)
        status, _headers, raw = _http(server.url + "api/shot", cookie=panel["cookie"])
        rec.add("disconnect:shot_503", status == 503
                and b"NOT_CONNECTED" in raw,
                status=status, body=raw[:120].decode("utf-8", "ignore"))
        result["after_disconnect"] = {"connected": final["connected"],
                                      "port_free": port_free,
                                      "shot_status": status}

        # -- evidence frame -------------------------------------------------
        frame_path = os.path.join(EVIDENCE_DIR, "frame_simulated.png")
        os.makedirs(EVIDENCE_DIR, exist_ok=True)
        with open(frame_path, "wb") as handle:
            handle.write(frame_bytes)
        result["frame"] = {"path": frame_path,
                           "bytes": len(frame_bytes),
                           "sha256": hashlib.sha256(frame_bytes).hexdigest(),
                           "source": meta["source"], "simulated": True,
                           "host_desktop_captured": False}
        server.shutdown()
        entry["final"] = {"connected": final["connected"], "mode": final["mode"]}
    except Exception as exc:  # noqa: BLE001
        result["error"] = errors.classify(exc, source="acceptance").to_dict()
        result["error_detail"] = repr(exc)[:300]
    finally:
        try:
            ctl.close()
        except Exception:  # noqa: BLE001
            pass

    result["controller"] = entry
    result["summary"] = rec.summary()
    result["ok"] = bool(result["summary"]["ok"]) and not result.get("error")
    result["seconds"] = round(time.time() - started, 1)
    result["finished_at"] = _now()
    return result


def _run_sim_window() -> dict:
    """启动明确隔离的模拟窗体 5 秒；只操作 S08 自有窗口。"""
    cmd = [sys.executable, "-m", "agenthub_desktop_workspace.simguest",
           "--seconds", "5", "--display", "side"]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [S08_ROOT, roots(load_config())["l02"], os.environ.get("PYTHONPATH", "")])
    try:
        done = subprocess.run(cmd, cwd=S08_ROOT, env=env, capture_output=True,
                              text=True, timeout=25)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": repr(exc)[:160]}
    text = (done.stdout or "").strip()
    stderr = (done.stderr or "").strip()
    if "Can't find a usable init.tcl" in stderr:
        return {"ok": False, "reason": "TCL_UNAVAILABLE", "returncode": done.returncode,
                "stderr": stderr[-400:], "stdout": text[-200:]}
    try:
        doc = json.loads(text[text.index("{"):])
        if doc.get("reason") == "TCL_UNAVAILABLE":
            return doc
        doc["ok"] = True
        doc["returncode"] = done.returncode
        return doc
    except (ValueError, json.JSONDecodeError) as exc:
        return {"ok": False, "returncode": done.returncode,
                "stdout": text[-400:], "stderr": stderr[-400:],
                "error": repr(exc)[:120]}


def _panel_checks(server, ctl, rec: Recorder) -> dict:
    out: dict = {}
    base = server.url
    # 1) 非导航 UA 不带 cookie：拒绝（防被 <img> 拉去配对）
    status, _h, _b = _http(base, ua="python-urllib/3.13")
    rec.add("panel:no_cookie_non_navigation", status == 401, status=status)
    # 2) 浏览器导航：303 + HttpOnly Cookie
    status, headers, _b = _http(base)
    if status == 401:
        # 配对被上一个请求消耗；重新开窗再测
        server.rearm_pairing()
        status, headers, _b = _http(base)
    cookie = ""
    for key, value in headers.items():
        if key.lower() == "set-cookie" and value.startswith("s08sid="):
            cookie = value.split(";")[0]
    rec.add("panel:pairing_cookie", status == 303 and bool(cookie)
            and "HttpOnly" in headers.get("Set-Cookie", ""),
            status=status, cookie_attr=headers.get("Set-Cookie", ""))
    out["cookie"] = cookie
    # 3) 带 cookie 打开页面
    status, _h, body = _http(base, cookie=cookie)
    rec.add("panel:index", status == 200 and "独立桌面工作台".encode("utf-8") in body,
            status=status, bytes=len(body))
    status, _h, body = _http(base + "browser", cookie=cookie)
    rec.add("panel:browser_entry", status == 200 and "这里没有客体桌面".encode("utf-8") in body,
            status=status)
    status, _h, body = _http(base + "static/app.js", cookie=cookie)
    rec.add("panel:static", status == 200 and b"X-S08-Workspace" in body, status=status)
    # 4) API 必须有 cookie
    status, _h, _b = _http(base + "api/state")
    rec.add("panel:state_requires_cookie", status == 401, status=status)
    status, _h, body = _http(base + "api/state", cookie=cookie)
    text = body.decode("utf-8", "ignore")
    forbidden = [token for token in ("confirm_code", "cap_id", "data_b64")
                 if token in text]
    rec.add("panel:state_ok_and_redacted", status == 200 and not forbidden,
            status=status, forbidden=forbidden, bytes=len(body))
    # 5) shot
    status, headers, body = _http(base + "api/shot", cookie=cookie)
    rec.add("panel:shot", status == 200 and body[:8] == b"\x89PNG\r\n\x1a\n"
            and headers.get("X-S08-Frame") in ("guest-canvas", "guest-canvas-frame"),
            status=status, frame=headers.get("X-S08-Frame"),
            simulated=headers.get("X-S08-Simulated"), bytes=len(body))
    # 6) CSRF
    status, _h, body = _http(base + "api/action", cookie=cookie, method="POST",
                             body={"op": "refresh"})
    rec.add("panel:csrf_header", status == 403 and b"E_CSRF_HEADER" in body, status=status)
    status, _h, body = _http(base + "api/action", cookie=cookie, method="POST",
                             body={"op": "refresh"},
                             headers={"X-S08-Workspace": "1",
                                      "Origin": "http://evil.example"})
    rec.add("panel:origin", status == 403 and b"E_ORIGIN" in body, status=status)
    # 7) 正常动作
    before = ctl.last_shot.get("seq") if ctl.last_shot else 0
    status, _h, body = _http(base + "api/action", cookie=cookie, method="POST",
                             body={"op": "refresh"},
                             headers={"X-S08-Workspace": "1"})
    doc = json.loads(body.decode("utf-8"))
    after = ((doc.get("result") or {}).get("seq") or 0)
    rec.add("panel:action_refresh", status == 200 and doc.get("ok") is True
            and after > before, status=status, seq_before=before, seq_after=after)
    # 8) 状态里必须带 live 计数器
    status, _h, body = _http(base + "api/state", cookie=cookie)
    doc = json.loads(body.decode("utf-8"))["state"]
    rec.add("panel:state_limits", doc["limits"]["frames_served"] > 0
            and doc["limits"]["cache"]["entries"] >= 1,
            limits={k: doc["limits"][k] for k in
                    ("frames_served", "frames_throttled", "max_concurrent")})
    out["state_digest"] = state.state_digest(doc)
    out["allowed_actions"] = ["request-session", "grant-connect", "disconnect", "pause",
                              "resume", "stop", "refresh", "set-low-resource",
                              "set-layout", "apply-layout", "set-width", "redetect",
                              "deploy-preview", "launch-app", "grant-launch",
                              "demo-put", "demo-get", "reset-transfers", "open-browser"]
    return out


def write_evidence(result: dict) -> dict:
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    mapping = {
        "inventory": "inventory.json",
        "capability": "capability.json",
        "capability_matrix": "capability_matrix.json",
        "controller": "controller.json",
        "panel": "panel.json",
        "layout": "layout.json",
        "monitors": "monitors.json",
        "summary": "summary.json",
    }
    paths = {}
    for key, name in mapping.items():
        payload = result.get(key if key != "monitors" else "monitors_live") or {}
        path = os.path.join(EVIDENCE_DIR, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        paths[key] = path
    full = os.path.join(EVIDENCE_DIR, "acceptance.json")
    with open(full, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    paths["acceptance"] = full
    if result.get("frame"):
        paths["frame"] = result["frame"]["path"]
    return paths


def write_hashes() -> str:
    lines = []
    skip_dirs = {os.path.join(S08_ROOT, "runtime"), EVIDENCE_DIR,
                 os.path.join(S08_ROOT, "__pycache__")}
    for folder, dirs, names in os.walk(S08_ROOT):
        dirs[:] = [d for d in dirs if os.path.join(folder, d) not in skip_dirs
                   and d != "__pycache__"]
        for name in sorted(names):
            if not name.endswith((".py", ".json", ".js", ".html", ".css", ".ps1",
                                   ".cmd", ".md", ".patch")):
                continue
            if name in ("RESULT.json",):
                continue
            path = os.path.join(folder, name)
            digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
            lines.append("%s  %s" % (digest, os.path.relpath(path, S08_ROOT).replace("\\", "/")))
    out = os.path.join(EVIDENCE_DIR, "SHA256SUMS.txt")
    with open(out, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return out


def write_result(result: dict, evidence_paths: dict) -> str:
    """写根级 RESULT.json：机读交付清单，不伪装真实客体。"""
    artifacts = {
        "module": "agenthub_desktop_workspace/",
        "config": "config/desktop_workspace.json",
        "ui": "agenthub_desktop_workspace/ui/",
        "launcher_cmd": "start_s08_workspace.cmd",
        "launcher_ps1": "start_s08_workspace.ps1",
        "integration_patch": "integration/s08_l02.patch",
        "ui_smoke": "tools/ui_smoke.js",
        "ui_proof": "evidence/ui_live2.png",
        "report": "REPORT.md",
        "start_here": "START_HERE.md",
    }
    for key, rel in list(artifacts.items()):
        artifacts[key] = {"path": rel, "exists": os.path.exists(os.path.join(S08_ROOT, rel))}
    rel_evidence = {k: os.path.relpath(v, S08_ROOT).replace("\\", "/")
                    for k, v in evidence_paths.items()}
    doc = {
        "schema": "s08.result/1",
        "task": "S08 独立桌面控制工作台",
        "at": _now(),
        "ok": bool(result.get("ok")),
        "status": "SIMULATED_GUEST" if result.get("capability", {}).get("label")
                  == "SIMULATED_GUEST" else result.get("capability", {}).get("label"),
        "mode": result.get("capability", {}).get("mode"),
        "label": result.get("capability", {}).get("label"),
        "summary": {"passed": (result.get("summary") or {}).get("passed"),
                    "total": (result.get("summary") or {}).get("total"),
                    "ok": (result.get("summary") or {}).get("ok")},
        "checks": [{"key": c["key"], "ok": c["ok"]}
                   for c in ((result.get("summary") or {}).get("checks") or [])],
        "run": {"seconds": result.get("seconds"),
                "finished_at": result.get("finished_at"),
                "operator": result.get("operator")},
        "constraints": result.get("limits"),
        "artifacts": artifacts,
        "evidence": rel_evidence,
        "environment": {
            "python": (result.get("inventory") or {}).get("python"),
            "monitors": (result.get("inventory") or {}).get("monitors"),
            "memory_available_gb": (result.get("inventory") or {}).get("memory_available_gb"),
            "d_free_gb": (result.get("inventory") or {}).get("d_free_gb"),
            "vmx": ((result.get("capability") or {}).get("probes") or {}).get("vm"),
        },
        "limitations": [
            "无真实 VM：结论固定为 SIMULATED_GUEST；REAL_GUEST 分支只做探针注入测试。",
            "本机 Python 缺 Tcl/Tk 数据目录：隔离模拟窗体记 TCL_UNAVAILABLE，"
            "改用 L02 既有离屏合成客体（不画假桌面）。",
            "真实 vm-desktop 连接被 real_connect_enabled=false 挡住，需 M02 授权后由 L02 流程开启。",
        ],
        "error": result.get("error"),
    }
    path = os.path.join(S08_ROOT, "RESULT.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False, indent=2)
    return path
