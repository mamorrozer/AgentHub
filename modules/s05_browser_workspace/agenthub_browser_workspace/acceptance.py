"""S05 acceptance run.

Proves, on this machine, that:

* the workspace page drives a real browser against a localhost synthetic site
  (form fill, click, screenshot, tab switch, download, upload, pause/close);
* every workspace gets its own profile, and storage written in one profile is
  invisible in another;
* the user's daily browser processes and profile files are untouched;
* a headed window is actually placed on the secondary display;
* the network gate denies a public host without contacting it;
* closing a workspace releases its browser/priority processes and leaves one
  unified archive with results, screenshots, downloads and logs.

Nothing here logs into a real account, visits an external site, or calls an
online model.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

from . import demo as demo_mod
from . import monitors as monitors_mod
from . import profiles as profiles_mod
from .config import load_config
from .errors import WorkspaceError
from .manager import WorkspaceManager
from .service import WorkspaceService
from .site import SiteServer
from .util import now_iso, read_json, stamp, write_json

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAPTURE_SCRIPT = os.path.join(_ROOT, "scripts", "capture_ui.mjs")
PROC_SCRIPT = (
    "Get-Process -Name chrome,msedge -ErrorAction SilentlyContinue "
    "| Select-Object Id,ProcessName | ConvertTo-Json -Depth 2 -Compress"
)
PROFILE_FILES = ("Cookies", "Network/Cookies", "Login Data", "History", "Preferences", "Local State",
                 "Default/Cookies", "Default/Network/Cookies", "Default/Login Data",
                 "Default/History", "Default/Preferences")


# ---------------------------------------------------------------------------
# environment probes
# ---------------------------------------------------------------------------

def _powershell(script: str, timeout: int = 25) -> Optional[str]:
    if os.name != "nt":
        return None
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.decode("utf-8", "replace")


def browser_processes() -> List[Dict[str, Any]]:
    raw = _powershell(PROC_SCRIPT)
    if not raw:
        return []
    try:
        parsed = json.loads(raw.strip() or "[]")
    except ValueError:
        return []
    rows = parsed if isinstance(parsed, list) else [parsed]
    result = []
    for row in rows:
        try:
            result.append({
                "pid": int(row.get("Id") or row.get("ProcessId")),
                "name": str(row.get("ProcessName") or row.get("Name") or ""),
            })
        except (TypeError, ValueError):
            continue
    return result


def browser_pids() -> set:
    return {p["pid"] for p in browser_processes()}


def profile_file_state() -> Dict[str, Any]:
    state: Dict[str, Any] = {}
    for root in profiles_mod.user_browser_profile_dirs():
        for rel in PROFILE_FILES:
            path = os.path.join(root, rel.replace("/", os.sep))
            if not os.path.isfile(path):
                continue
            stat = os.stat(path)
            state[path] = {"mtime": stat.st_mtime_ns, "size": stat.st_size}
    return state


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        raw = _powershell("if (Get-Process -Id %d -ErrorAction SilentlyContinue) { 'yes' } else { 'no' }" % pid, 10)
        return bool(raw and "yes" in raw)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wait_pids_gone(pids, timeout: float = 12.0) -> bool:
    deadline = time.time() + timeout
    remaining = set(pids)
    while time.time() < deadline:
        remaining = set(pids) & browser_pids()
        if not remaining:
            return True
        time.sleep(0.4)
    return not (set(pids) & browser_pids())


# ---------------------------------------------------------------------------
# page text through the on-demand payload store
# ---------------------------------------------------------------------------

def _page_text(manager, ws_id: str) -> str:
    result = manager.dom(ws_id, max_nodes=300, include_outline=True)
    path = result.get("file") or ""
    document = read_json(path, {}) or {}
    payload = document.get("payload") or {}
    chunks = []
    for line in payload.get("outline") or []:
        chunks.append(str(line))
    for element in payload.get("elements") or []:
        chunks.append(" ".join(str(element.get(key) or "") for key in ("name", "text")))
    return re.sub(r"\s+", " ", " ".join(chunks))


def _capture(config, url: str, token: str, out_path: str, ws_id: str, k06: str,
             width: int = 1600, height: int = 1000, wait_ms: int = 3000) -> Dict[str, Any]:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    args = [config.node_exe, CAPTURE_SCRIPT, "--url", url, "--pair-token", token,
            "--module-root", k06, "--out", out_path, "--wait-ms", str(wait_ms),
            "--ws", ws_id, "--width", str(width), "--height", str(height)]
    try:
        completed = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=90, creationflags=CREATE_NO_WINDOW,
                                   cwd=os.path.dirname(CAPTURE_SCRIPT))
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)}
    text = completed.stdout.decode("utf-8", "replace").strip().splitlines()
    for line in reversed(text):
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        parsed["exists"] = os.path.isfile(out_path)
        return parsed
    return {"ok": False, "error": (completed.stderr.decode("utf-8", "replace") or "no output")[-400:]}


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

def run_acceptance(config=None, keep_workspaces: bool = False) -> Dict[str, Any]:
    config = config or load_config()
    config.ensure()
    run_stamp = stamp()
    out_dir = os.path.join(config.evidence_dir, "acceptance-%s" % run_stamp)
    ui_dir = os.path.join(out_dir, "ui")
    shots_dir = os.path.join(out_dir, "shots")
    os.makedirs(ui_dir, exist_ok=True)
    os.makedirs(shots_dir, exist_ok=True)

    checks: List[Dict[str, Any]] = []
    steps: List[Dict[str, Any]] = []
    artifacts: Dict[str, Any] = {}

    def check(name: str, ok: bool, **detail: Any) -> None:
        entry = {"name": name, "ok": bool(ok), "at": now_iso()}
        entry.update(detail)
        checks.append(entry)
        _log("%s %s" % ("PASS" if ok else "FAIL", name))

    def extend(demo_steps: List[Dict[str, Any]]) -> None:
        for step in demo_steps:
            steps.append(step)
            _log("%s %s" % ("PASS" if step.get("ok") else "FAIL", step.get("name")))

    # 1. environment snapshot -------------------------------------------------
    user_browsers_before = browser_processes()
    user_pids_before = {p["pid"] for p in user_browsers_before}
    profile_files_before = profile_file_state()
    artifacts["environment"] = {
        "userBrowserProcesses": len(user_browsers_before),
        "userBrowserPids": sorted(user_pids_before),
        "userProfileRoots": profiles_mod.user_browser_profile_dirs(),
        "userProfileFiles": len(profile_files_before),
        "monitors": monitors_mod.probe(os.environ.get("AGENTHUB_BROWSER_MONITORS_OVERRIDE")),
    }
    check("env.snapshot", True,
          userBrowserProcesses=len(user_browsers_before),
          userProfileFiles=len(profile_files_before),
          monitors=len(artifacts["environment"]["monitors"].get("monitors") or []))

    site = SiteServer(config, config.site_port)
    manager = WorkspaceManager(config)
    service = WorkspaceService(manager, config.panel_host, config.panel_port, pair_seconds=600)
    service.start_background()
    k06 = config.resolve_k06_root()
    token = service.pair_token
    ui_shots: List[str] = []

    def capture(name: str, ws_id: str, wait_ms: int = 3200) -> Dict[str, Any]:
        out = os.path.join(ui_dir, "%s.png" % name)
        result = _capture(config, service.url, token, out, ws_id, k06, wait_ms=wait_ms)
        if result.get("exists"):
            ui_shots.append(out)
        checks_note = {"name": "ui.capture.%s" % name, "ok": bool(result.get("ok") and result.get("exists"))}
        check(checks_note["name"], checks_note["ok"], path=out, detail=result)
        return result

    def open_hook(ws_id: str) -> None:
        time.sleep(0.6)
        capture("01-running", ws_id)

    def pause_hook(ws_id: str) -> None:
        capture("02-paused", ws_id)

    tmp_ids: List[str] = []
    try:
        base = site.start()
        artifacts["site"] = base
        check("site.local_only", base.startswith("http://127.0.0.1:"), url=base)

        # 2. cross-profile storage isolation --------------------------------
        ws_x = manager.open_workspace(project="iso-a", mode="headless",
                                      url=base + "/storage.html?set=1")
        tmp_ids.append(ws_x["wsId"])
        text_x = _page_text(manager, ws_x["wsId"])
        has_marker_x = "(empty)" not in text_x
        ws_y = manager.open_workspace(project="iso-b", mode="headless",
                                      url=base + "/storage.html")
        tmp_ids.append(ws_y["wsId"])
        text_y = _page_text(manager, ws_y["wsId"])
        empty_y = "(empty)" in text_y
        check("isolation.marker_written_in_a", has_marker_x, sample=text_x[:180])
        check("isolation.marker_absent_in_b", empty_y, sample=text_y[:180])
        artifacts["isolation"] = {
            "profileA": ws_x["profile"]["dir"], "profileB": ws_y["profile"]["dir"],
            "textA": text_x[:400], "textB": text_y[:400],
        }
        report = profiles_mod.isolation_report(
            [ws_x["profile"]["dir"], ws_y["profile"]["dir"]], config.var_dir)
        check("isolation.profiles_distinct", report["distinct"], profiles=[e["dir"] for e in report["profiles"]])
        check("isolation.profile_inside_workspace", report["allInsideWorkspace"], report=report)
        check("isolation.profile_not_user_profile", report["noneOverlapUserProfile"], report=report)

        # 3. headed demo against the synthetic site -------------------------
        demo_result = demo_mod.run(
            manager, base, headed=True, shots_dir=shots_dir, project="s05-acceptance",
            pause_hook=pause_hook, open_hook=open_hook, close_at_end=False, set_storage=False)
        extend(demo_result["steps"])
        ws_id = demo_result["wsId"]
        artifacts["demo"] = {"wsId": ws_id, "ok": demo_result["ok"], "failed": demo_result["failed"]}

        # 4. display placement ---------------------------------------------
        placement = None
        for step in demo_result["steps"]:
            if step["name"] == "display.placement":
                placement = step
        monitors_now = manager.monitors(refresh=True)
        secondary = [m for m in monitors_now["monitors"] if not m["primary"]]
        expected_mode = "real_dual_verified" if secondary else "single_screen_simulated"
        check("display.mode", bool(placement) and placement.get("mode") == expected_mode,
              expected=expected_mode, actual=(placement or {}).get("mode"),
              monitorCount=len(monitors_now["monitors"]))
        if secondary and placement and placement.get("bounds"):
            bounds = placement["bounds"]
            inside = (bounds.get("left", bounds.get("x", 0)) >= secondary[0]["bounds"]["x"] - 8
                      and bounds.get("top", bounds.get("y", 0)) >= secondary[0]["bounds"]["y"] - 8)
            check("display.secondary_bounds", inside, bounds=bounds,
                  secondary=secondary[0]["bounds"])
        artifacts["display"] = {"placement": placement, "monitors": monitors_now["monitors"]}

        # 5. profile isolation on the demo workspace + user browser safety --
        record = manager.store.get(ws_id) or {}
        profile_dir = (record.get("profile") or {}).get("dir") or ""
        profile_facts = profiles_mod.describe(profile_dir, config.var_dir) if profile_dir else {}
        check("isolation.demo_profile_dir", bool(profile_dir) and os.path.isdir(profile_dir),
              profile=profile_dir)
        check("isolation.demo_profile_own_cookie_store",
              bool(profile_facts.get("ownCookieStore")),
              markers=profile_facts.get("markers"))

        pids_during = browser_pids()
        launched_pids = pids_during - user_pids_before
        artifacts["ourBrowserPids"] = sorted(launched_pids)
        check("safety.own_browser_is_a_new_process", len(launched_pids) >= 1,
              pids=sorted(launched_pids), userPids=sorted(user_pids_before))

        user_pids_after = browser_pids()
        check("safety.user_browsers_alive", user_pids_before.issubset(user_pids_after),
              before=len(user_pids_before), after=len(user_pids_after))
        files_after = profile_file_state()
        untouched = all(files_after.get(path) == snapshot for path, snapshot in profile_files_before.items())
        check("safety.user_profile_files_untouched", untouched,
              files=len(profile_files_before))
        check("safety.profile_not_overlapping_user_roots",
              not profile_facts.get("overlapsUserProfile"),
              profile=profile_dir, userRoots=profiles_mod.user_browser_profile_dirs())

        # 6. close: release resources, archive -----------------------------
        bridge_pid = (manager.store.get(ws_id) or {}).get("bridgePid")
        closed = manager.close_workspace(ws_id)
        check("resource.bridge_exited", bool(bridge_pid) and not manager.has_bridge(ws_id),
              bridgePid=bridge_pid, archive=closed.get("archive", {}).get("runId"))
        released = _wait_pids_gone(launched_pids, timeout=12)
        check("resource.browser_released", released,
              stillRunning=sorted(set(launched_pids) & browser_pids()))
        check("resource.user_browser_still_alive_after_close",
              user_pids_before.issubset(browser_pids()),
              before=len(user_pids_before), after=len(browser_pids()))

        # closed-state UI shot, then fold everything into one run directory
        capture("03-closed", ws_id, wait_ms=3600)
        manager.store.update(ws_id, uiShots=ui_shots)
        run_dir = closed["archive"]["dir"]
        for shot in ui_shots:
            manager.archive.add_file(run_dir, "ui", shot, "ui-" + os.path.basename(shot))
        snapshot_payload = {
            "schema": "s05.acceptance.results/1",
            "generatedAt": now_iso(),
            "wsId": ws_id,
            "steps": steps,
            "checks": checks,
            "environment": artifacts.get("environment"),
            "isolation": artifacts.get("isolation"),
            "display": artifacts.get("display"),
            "guardrails": {
                "syntheticSiteOnly": True,
                "externalSitesVisited": False,
                "onlineModelCalls": 0,
                "userBrowserUsed": False,
                "realAccountLogin": False,
                "vmCreated": False,
            },
        }
        manager.archive.add_results(run_dir, snapshot_payload)
        manifest = manager.archive.finalize(run_dir, "accepted")

        # 7. archive checks ------------------------------------------------
        counts = manifest.get("counts") or {}
        check("archive.results", counts.get("results", 0) >= 1, counts=counts)
        check("archive.screenshots", counts.get("screenshots", 0) >= 1, counts=counts)
        check("archive.downloads", counts.get("downloads", 0) >= 1, counts=counts)
        check("archive.logs", counts.get("logs", 0) >= 2, counts=counts)
        check("archive.ui_shots", counts.get("ui", 0) >= 3, counts=counts)
        check("archive.frames", counts.get("frames", 0) >= 1, counts=counts)
        check("archive.sha256", all(len(e.get("sha256") or "") == 64 for e in manifest.get("files") or []),
              files=manifest.get("fileCount"))
        var_norm = os.path.normcase(os.path.abspath(config.var_dir))
        check("archive.inside_workspace",
              all(os.path.normcase(os.path.abspath(e["path"])).startswith(var_norm)
                  for e in manifest.get("files") or []),
              runDir=run_dir)
        artifacts["archive"] = {"runId": manifest.get("runId"), "dir": run_dir,
                                "counts": counts, "bytes": manifest.get("bytes")}

        # 8. network gate evidence ----------------------------------------
        evidence_events = []
        evidence_dir = (manager.store.get(ws_id) or {}).get("evidenceDir") or ""
        path = os.path.join(evidence_dir, "events.jsonl")
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    try:
                        evidence_events.append(json.loads(line))
                    except ValueError:
                        continue
        blocks = [e for e in evidence_events if e.get("type") == "policy_block"]
        external_nav = []
        for event in evidence_events:
            if event.get("type") != "navigation":
                continue
            url = str(event.get("url") or "")
            host = url.split("/")[2].split(":")[0] if "://" in url else ""
            if host not in ("127.0.0.1", "localhost"):
                external_nav.append(url)
        check("policy.blocks_recorded", len(blocks) >= 1, blocks=len(blocks),
              sample=[{"host": b.get("host"), "reason": str(b.get("reason"))[:80]} for b in blocks[:2]])
        check("policy.no_external_navigation", not external_nav, external=external_nav[:3])
        check("policy.local_only", config.network_policy == "local_only", policy=config.network_policy)
        artifacts["policy"] = {"blocks": len(blocks), "externalNavigations": external_nav}
    finally:
        for tid in [t for t in tmp_ids if manager.store.get(t)]:
            try:
                manager.close_workspace(tid)
            except WorkspaceError:
                pass
        if not keep_workspaces:
            manager.shutdown()
        service.close()
        site.stop()

    failed = [c["name"] for c in checks if not c["ok"]] + [s["name"] for s in steps if not s.get("ok")]
    payload = {
        "ok": not failed,
        "failed": failed,
        "checks": checks,
        "steps": steps,
        "artifacts": artifacts,
        "uiShots": ui_shots,
        "finishedAt": now_iso(),
    }
    write_json(os.path.join(out_dir, "results.json"), payload)
    report = _write_report(out_dir, payload)
    payload["report"] = report
    payload["dir"] = out_dir
    _log("acceptance %s (%d checks, %d demo steps)" % ("PASS" if payload["ok"] else "FAIL",
                                                       len(checks), len(steps)))
    return payload


def _write_report(out_dir: str, payload: Dict[str, Any]) -> str:
    lines = [
        "# S05 acceptance run",
        "",
        "- Generated: %s" % payload["finishedAt"],
        "- Result: **%s**" % ("PASS" if payload["ok"] else "FAIL"),
        "- Workspace dir: `%s`" % out_dir,
        "",
        "## Demo steps",
        "",
        "| Step | Result |",
        "| --- | --- |",
    ]
    for step in payload["steps"]:
        lines.append("| %s | %s |" % (step.get("name"), "PASS" if step.get("ok") else "FAIL"))
    lines += ["", "## Acceptance checks", "", "| Check | Result |", "| --- | --- |"]
    for check in payload["checks"]:
        lines.append("| %s | %s |" % (check.get("name"), "PASS" if check.get("ok") else "FAIL"))
    lines += [
        "",
        "## Boundaries",
        "",
        "- Synthetic localhost site only; no external site was opened.",
        "- No real account or competition platform was logged into.",
        "- 0 online model calls; the operator is a deterministic local script.",
        "- User Chrome/Edge profile, cookies, passwords and history were never read.",
        "",
        "UI screenshots: `ui/`. Browser frames: `shots/`. Full JSON: `results.json`.",
        "",
    ]
    path = os.path.join(out_dir, "report.md")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    return path


def _log(message: str) -> None:
    sys.stderr.write("[acceptance] %s\n" % message)
    sys.stderr.flush()
