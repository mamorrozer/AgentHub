# -*- coding: utf-8 -*-
"""P03 真实使用验收（一次启动，真实 HTTP，不产生模型请求）。

用法::

    python -B -X utf8 scripts/p03_acceptance.py [--port 8799] [--out evidence/p03_acceptance.json]

流程：用临时数据根启动控制台 → 浏览器会话（Cookie）依次请求使用首页、
UX API、原有页面 → 校验审批动作被拒 → 停止 → 确认端口关闭。
不写真实项目数据，不改 config/cost_mode.json。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
PY = str(PY) if Path(PY).is_file() else sys.executable

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"check": name, "ok": bool(ok), "detail": detail})
    print("[%s] %-42s %s" % ("PASS" if ok else "FAIL", name, detail))
    return ok


def free_port(start: int = 8790) -> int:
    for port in range(start, start + 40):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("找不到空闲端口")


class Client:
    def __init__(self):
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def get(self, url: str, timeout: float = 8.0):
        req = urllib.request.Request(url, headers={"Accept": "*/*"})
        return self._do(req, timeout)

    def post(self, url: str, payload: dict, token: str = None):
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Origin": url.rsplit("/api/", 1)[0]}
        if token:
            headers["X-L05-Token"] = token
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        return self._do(req)

    def _do(self, req, timeout: float = 8.0):
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()


def env_for(data_root: Path, port: int) -> dict:
    env = dict(os.environ)
    env.update({"AGENTHUB_DATA_DIR": str(data_root), "L05_DATA_DIR": str(data_root),
                "AGENTHUB_PANEL_PORT": str(port), "PYTHONPATH": str(ROOT),
                "PYTHONIOENCODING": "utf-8"})
    env.pop("AGENTHUB_N02_CONFIG", None)
    return env


def run_cli(args: list[str], env: dict, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-B", "-X", "utf8", "-m", "agenthub_ux"] + args,
                          cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--out", default=str(ROOT / "evidence" / "p03_acceptance.json"))
    parser.add_argument("--keep-running", action="store_true")
    args = parser.parse_args(argv)
    port = args.port or free_port()
    tmp = tempfile.TemporaryDirectory()
    data_root = Path(tmp.name) / "data"
    env = env_for(data_root, port)
    base = "http://127.0.0.1:%d" % port
    started = time.time()
    ok_all = True
    try:
        start = run_cli(["start", "--no-open", "--port", str(port)], env)
        ok_all &= check("launcher.start", start.returncode == 0 and "控制台已启动" in start.stdout,
                        (start.stdout + start.stderr).strip().splitlines()[-1:][0] if start.stdout else "")

        status = run_cli(["status", "--json"], env)
        doc = json.loads(status.stdout) if status.returncode == 0 else {}
        ok_all &= check("launcher.status.json", bool(doc.get("running")),
                        "state=%s pid=%s" % (doc.get("state"), doc.get("pid")))

        client = Client()
        code, body = client.get(base + "/start.html")
        text = body.decode("utf-8", "replace")
        ok_all &= check("page.start_html", code == 200 and "使用首页" in text,
                        "HTTP %s, %d bytes" % (code, len(body)))

        code_js, js = client.get(base + "/start.js")
        ok_all &= check("page.start_js", code_js == 200 and b"ux/overview" in js,
                        "HTTP %s" % code_js)

        code, body = client.get(base + "/")
        ok_all &= check("page.index_still_served", code == 200 and b"app.js" in body,
                        "HTTP %s" % code)

        code, body = client.get(base + "/api/l05/bootstrap")
        boot = json.loads(body) if code == 200 else {}
        token = ((boot.get("data") or {}).get("security") or {}).get("state_token", "")
        ok_all &= check("api.bootstrap_token", bool(token), "token len=%d" % len(token))

        code, body = client.get(base + "/api/l05/ux/overview")
        doc = json.loads(body) if code == 200 else {}
        view = doc.get("data") or {}
        manifest = json.loads((ROOT / "VERSION.json").read_text(encoding="utf-8-sig"))
        ok_all &= check("api.ux_overview", code == 200 and view.get("schema") == "agenthub.ux.overview/1",
                        "HTTP %s" % code)
        ok_all &= check("api.version_matches_manifest",
                        view.get("identity", {}).get("version") == manifest.get("version"),
                        "%s vs %s" % (view.get("identity", {}).get("version"), manifest.get("version")))
        ok_all &= check("api.data_root_is_env",
                        str(view.get("identity", {}).get("data_root", "")).lower()
                        == str(Path(data_root).resolve()).lower(),
                        view.get("identity", {}).get("data_root", ""))
        ok_all &= check("api.four_workflows",
                        len(view.get("workflows", {}).get("items") or []) == 4,
                        "count=%s" % len(view.get("workflows", {}).get("items") or []))
        ok_all &= check("api.banners_present", isinstance(view.get("banners"), list),
                        "banners=%d" % len(view.get("banners") or []))

        code, body = client.get(base + "/api/l05/ux/doctor")
        doc = json.loads(body) if code == 200 else {}
        d = doc.get("data") or {}
        ok_all &= check("api.ux_doctor", code == 200 and d.get("schema") == "agenthub.ux.doctor/1",
                        "%s OK=%s WARN=%s FAIL=%s" % (d.get("status"), (d.get("counts") or {}).get("OK"),
                                                      (d.get("counts") or {}).get("WARN"),
                                                      (d.get("counts") or {}).get("FAIL")))

        code, body = client.post(base + "/api/l05/ux/action", {"action": "cost-mode", "enabled": False})
        ok_all &= check("api.post_requires_token", code in (401, 403),
                        "HTTP %s (no token)" % code)

        code, body = client.post(base + "/api/l05/ux/action", {"action": "approve-task"}, token)
        refused = json.loads(body) if body else {}
        ok_all &= check("api.approval_refused", code == 403 and
                        refused.get("code") == "UX_FORBIDDEN",
                        "HTTP %s code=%s" % (code, refused.get("code")))

        code, body = client.get(base + "/api/l05/ux/report")
        ok_all &= check("api.report_requires_project", code == 403,
                        "HTTP %s" % code)

        code, body = client.get(base + "/api/l05/home")
        ok_all &= check("legacy.home_ok", code == 200, "HTTP %s" % code)
        code, body = client.get(base + "/?view=workspace")
        ok_all &= check("page.workspace_view", code == 200 and b"app.js" in body, "HTTP %s" % code)

        if not args.keep_running:
            stop = run_cli(["stop"], env)
            ok_all &= check("launcher.stop", stop.returncode == 0, stop.stdout.strip()[:80])
            closed = False
            for _ in range(20):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        time.sleep(0.3)
                except OSError:
                    closed = True
                    break
            ok_all &= check("launcher.port_closed", closed, "port %d" % port)
    finally:
        if not args.keep_running:
            try:
                run_cli(["stop"], env, timeout=30)
            except Exception:  # noqa: BLE001
                pass
        tmp.cleanup()

    summary = {"schema": "agenthub.ux.acceptance/1", "port": port,
               "duration_s": round(time.time() - started, 1),
               "passed": len([r for r in RESULTS if r["ok"]]),
               "failed": len([r for r in RESULTS if not r["ok"]]),
               "checks": RESULTS}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n%d passed / %d failed · %ss · %s" % (summary["passed"], summary["failed"],
                                                 summary["duration_s"], out))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
