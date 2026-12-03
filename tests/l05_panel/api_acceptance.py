# -*- coding: utf-8 -*-
"""L05 HTTP interface acceptance against a running loopback console.

Usage:  python -B tests/api_acceptance.py [--base http://127.0.0.1:8910]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence" / "l05_api_acceptance.json"


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.token = ""
        self.current = ""
        self.owner = ""

    def get(self, path: str, mode: str = "", project: str = ""):
        url = self.base + path
        parts = []
        if mode:
            parts.append("mode=" + mode)
        if project:
            parts.append("project=" + quote(project, safe=""))
        if parts:
            url += ("&" if "?" in url else "?") + "&".join(parts)
        req = urllib.request.Request(url)
        return self._open(req)

    def post(self, path: str, body: dict, mode: str = "", origin=None, token=True):
        url = self.base + path + (("?mode=" + mode) if mode else "")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if origin is not None:
            headers["Origin"] = origin
        elif origin is None:
            headers["Origin"] = self.base
        if token:
            headers["X-L05-Token"] = self.token
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        return self._open(req)

    def _open(self, req):
        try:
            with self.opener.open(req, timeout=20) as resp:
                raw = resp.read()
                try:
                    return resp.status, json.loads(raw.decode("utf-8")), dict(resp.headers)
                except ValueError:
                    return resp.status, raw, dict(resp.headers)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw.decode("utf-8")), dict(exc.headers)
            except ValueError:
                return exc.code, raw, dict(exc.headers)


def unwrap(status: int, doc):
    if isinstance(doc, dict):
        return doc.get("data") or {}
    return {}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8910")
    args = parser.parse_args()
    c = Client(args.base)
    checks = []

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})

    # session + bootstrap
    st, _, headers = c.get("/")
    check("index_with_cookie", st == 200 and any(
        getattr(cookie, "name", "") == "l05_session" for cookie in c.jar), "HTTP %s" % st)
    st, doc, _ = c.get("/api/l05/bootstrap")
    boot = unwrap(st, doc)
    c.token = (boot.get("security") or {}).get("state_token") or ""
    c.current = boot.get("current") or ""
    c.owner = (boot.get("approval") or {}).get("owner") or "Song"
    check("bootstrap", st == 200 and bool(c.token), "token=%s" % bool(c.token))

    # 8 pages, live + fixture
    for mode in ("", "fixture"):
        for view in ("home", "ai", "tasks", "workspace", "cost", "files", "history", "settings"):
            st, doc, _ = c.get("/api/l05/" + view, mode=mode, project=c.current)
            data = unwrap(st, doc)
            ok = st == 200 and data.get("view") == view and bool(data.get("blocks"))
            if mode == "fixture":
                ok = ok and data.get("mode") == "fixture" and data.get("data_state") == "fixture"
                ok = ok and (data.get("provenance") or {}).get("fixture") is True
            else:
                ok = ok and data.get("mode") == "live"
            check(("fixture" if mode else "live") + "_page_" + view, ok,
                  "state=%s blocks=%s" % (data.get("data_state"), len(data.get("blocks") or {})))

    # security negatives
    st, doc, _ = c.post("/api/l05/budget/approve", {}, token=False)
    check("post_requires_token", st == 403, "HTTP %s" % st)
    st, doc, _ = c.post("/api/l05/budget/approve", {}, origin="http://evil.example")
    check("post_rejects_origin", st == 403, "HTTP %s" % st)
    st, doc, _ = c.post("/api/l05/settings/grant", {"amount": 5})
    check("direct_grant_removed", st == 410, "HTTP %s code=%s" % (st, (doc or {}).get("code")))
    st, doc, _ = c.post("/api/l05/budget/request",
                        {"project": c.current, "client": "doubao", "amount": 9})
    check("amount_out_of_range", st == 400, "HTTP %s" % st)
    st, doc, _ = c.get("/api/l05/workspace/shot?session=none")
    check("screenshot_requires_managed_session", st in (403, 404, 409), "HTTP %s" % st)
    st, doc, _ = c.get("/api/l05/artifact", project=c.current, mode="")
    # missing path -> 403
    check("artifact_requires_path", st == 403, "HTTP %s" % st)

    # budget: request -> wrong code -> owner approval
    st, doc, _ = c.post("/api/l05/budget/request",
                        {"project": c.current, "client": "doubao", "amount": 2,
                         "requested_by": c.owner})
    req = unwrap(st, doc)
    check("budget_request_pending", st == 200 and req.get("request", {}).get("status") == "pending",
          "HTTP %s" % st)
    rid = req.get("request", {}).get("id")
    code = req.get("approval_code")
    phrase = req.get("request", {}).get("confirm_phrase")
    st, doc, _ = c.post("/api/l05/budget/approve",
                        {"request_id": rid, "approval_code": "WRONG000",
                         "confirm_text": phrase, "approved_by": c.owner})
    check("budget_wrong_code_rejected", st == 403, "HTTP %s" % st)
    st, doc, _ = c.post("/api/l05/budget/approve",
                        {"request_id": rid, "approval_code": code,
                         "confirm_text": phrase, "approved_by": c.owner})
    approved = unwrap(st, doc)
    check("budget_approval_writes_ledger",
          st == 200 and approved.get("ledger_after") == (
              approved.get("ledger_before") or 0) + 2,
          "before=%s after=%s" % (approved.get("ledger_before"),
                                  approved.get("ledger_after")))

    # authorization revoke / restore
    target = "projects/proj_20261202_191307"
    st, doc, _ = c.post("/api/l05/files/revoke",
                        {"project": target, "by": c.owner,
                         "reason": "L05 acceptance", "confirm": "REVOKE"})
    rev = unwrap(st, doc)
    checks_revoke = (rev.get("after") or {}).get("checks") or []
    check("files_revoke_calls_authorization",
          st == 200 and rev.get("via") == "core.authorization"
          and all(x.get("code") == "CLIENT_DISABLED" for x in checks_revoke),
          "via=%s all_denied=%s" % (rev.get("via"), (rev.get("after") or {}).get("all_denied")))
    st, doc, _ = c.post("/api/l05/files/restore", {"project": target, "by": c.owner,
                                                   "confirm": "RESTORE"})
    res = unwrap(st, doc)
    check("files_restore", st == 200, "HTTP %s" % st)

    # controller truth
    st, doc, _ = c.get("/api/l05/tasks", project="projects/proj_20261202_191202")
    tasks = unwrap(st, doc)
    reasons = [r.get("reason_code") for r in (tasks.get("blocks") or {}).get("groups", {}).get("failed", [])]
    check("failure_reason_from_controller", "ARTIFACT_MISSING" in reasons, str(reasons))
    st, doc, _ = c.post("/api/l05/task/control",
                        {"project": "projects/proj_20261202_191246", "control": "resume"})
    check("task_control_real", st == 200, "HTTP %s" % st)

    # workspace unavailable without managed session
    st, doc, _ = c.get("/api/l05/workspace")
    ws = unwrap(st, doc)
    envs = {e.get("id"): e for e in (ws.get("blocks") or {}).get("environments", [])}
    check("browser_unavailable_no_session",
          envs.get("L03_browser", {}).get("state") == "unavailable", envs.get("L03_browser", {}).get("state"))
    check("vm_unavailable_no_session",
          envs.get("L02_vm", {}).get("state") == "unavailable", envs.get("L02_vm", {}).get("state"))

    # fixture isolation: state + ledger hash unchanged
    state_file = ROOT / "data" / "projects" / "proj_20261202_191246" / ".agenthub_personal" / "state.json"
    before = hashlib.sha256(state_file.read_bytes()).hexdigest() if state_file.is_file() else None
    st, doc, _ = c.post("/api/l05/action", {"action": "budget/approve", "request_id": "BR-FIXTURE",
                                            "amount": 5, "mode": "fixture"}, mode="fixture")
    sim = unwrap(st, doc)
    after = hashlib.sha256(state_file.read_bytes()).hexdigest() if state_file.is_file() else None
    check("fixture_never_touches_ledger",
          st == 200 and sim.get("simulated") is True and sim.get("ledger_written") is False,
          "simulated=%s ledger=%s" % (sim.get("simulated"), sim.get("ledger_written")))
    check("fixture_state_hash_unchanged", before == after, "hash_same=%s" % (before == after))

    # distribution: no duplicated core source
    check("no_second_core_copy", not (ROOT / "app" / "agenthub_core").exists(),
          "app/agenthub_core exists=%s" % (ROOT / "app" / "agenthub_core").exists())
    core = Path((json.loads((ROOT / "config" / "l05.json").read_text(encoding="utf-8-sig"))
                 .get("core_dir") or ""))
    check("core_outside_l05", ROOT.resolve() not in core.resolve().parents,
          "core=%s" % core)

    report = {
        "schema": "agenthub.l05.api-acceptance/1",
        "base": c.base, "checked_at": boot.get("generated_at"),
        "total": len(checks), "passed": sum(1 for x in checks if x["ok"]),
        "failed": [x for x in checks if not x["ok"]], "checks": checks,
    }
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"total": report["total"], "passed": report["passed"],
                      "failed": len(report["failed"])}, ensure_ascii=False))
    for item in report["failed"]:
        print("FAIL", item["name"], item["detail"])
    return 0 if report["failed"] == [] else 1


if __name__ == "__main__":
    sys.exit(main())
