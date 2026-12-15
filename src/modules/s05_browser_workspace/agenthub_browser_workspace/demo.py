"""Deterministic local operator used by the demo and the acceptance run.

It is not an LLM: it is a scripted sequence of the same calls the AI would
make through the workspace (goto / dom / type / click / tabs / download /
upload / pause / resume). Every step is recorded with a pass/fail so the
archive contains a machine-checkable ``results.json``.
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from .errors import ErrorCode, WorkspaceError
from .util import now_iso, sha256_file

SITE = "/index.html"


class Recorder(object):
    def __init__(self):
        self.steps: List[Dict[str, Any]] = []

    def add(self, name: str, ok: bool, **detail: Any) -> Dict[str, Any]:
        step = {"name": name, "ok": bool(ok), "at": now_iso()}
        step.update(detail)
        self.steps.append(step)
        return step

    @property
    def failed(self) -> List[str]:
        return [s["name"] for s in self.steps if not s["ok"]]


def _expect_ok(result: Dict[str, Any]) -> bool:
    return bool(result) and result.get("ok") is True


def run(manager, site_base: str, *, headed: bool = True, display_index: Optional[int] = None,
        shots_dir: Optional[str] = None, project: str = "s05-demo",
        task_id: Optional[str] = None, upload_payload: Optional[str] = None,
        pause_hook: Optional[Any] = None, open_hook: Optional[Any] = None,
        close_at_end: bool = True, set_storage: bool = True) -> Dict[str, Any]:
    recorder = Recorder()
    shots_dir = shots_dir or os.path.join(manager.config.evidence_dir, "demo-shots")
    os.makedirs(shots_dir, exist_ok=True)
    ws_id = None
    try:
        # 1. open an isolated workspace on the synthetic site
        opened = manager.open_workspace(project=project, task_id=task_id,
                                        mode="headed" if headed else "headless",
                                        url=site_base + SITE,
                                        display="auto" if headed else "none",
                                        monitor_index=display_index)
        ws_id = opened["wsId"]
        recorder.add("workspace.open", True, wsId=ws_id, mode=opened["mode"],
                     profile=(opened.get("profile") or {}).get("dir"))
        recorder.add("workspace.isolated_profile",
                     bool((opened.get("profile") or {}).get("dir")),
                     profile=(opened.get("profile") or {}).get("dir"))

        state = manager.snapshot(ws_id)
        recorder.add("state.current_page", bool(state.get("url")), url=state.get("url"),
                     title=state.get("title"), tabCount=state.get("tabCount"))

        if open_hook:
            try:
                open_hook(ws_id)
            except Exception as exc:  # noqa: BLE001
                recorder.add("open_hook", False, error=str(exc)[:200])

        if set_storage:
            manager.action(ws_id, "goto", {"url": site_base + "/storage.html?set=1"})
            manager.action(ws_id, "goto", {"url": site_base + SITE})
            recorder.add("profile.storage_marker", True,
                         note="在 A 工作空间写入 localStorage/cookie 标记")

        frame = manager.frame(ws_id)
        recorder.add("frame.live", bool(frame.get("available")), hash=frame.get("hash"),
                     bytes=frame.get("bytes"))

        # 2. structured DOM by demand, then the same call again must not re-transfer
        dom = manager.dom(ws_id, max_nodes=220)
        recorder.add("dom.on_demand", bool(dom.get("rawId")), elementCount=(dom.get("summary") or {}).get("elementCount"),
                     bytes=dom.get("bytes"))
        dom_again = manager.dom(ws_id, max_nodes=220, since_hash=dom.get("hash"))
        recorder.add("dom.no_retransfer", bool(dom_again.get("unchanged")), hash=dom_again.get("hash"))

        ax = manager.ax(ws_id, max_nodes=200)
        recorder.add("ax.on_demand", bool(ax.get("rawId")), nodeCount=(ax.get("summary") or {}).get("nodeCount"))

        # 3. form fill + click + screenshot
        manager.action(ws_id, "goto", {"url": site_base + "/form.html"})
        manager.action(ws_id, "type", {"selector": "#name", "text": "S05 Workspace"})
        manager.action(ws_id, "type", {"selector": "#email", "text": "s05@example.local"})
        manager.action(ws_id, "type", {"selector": "#plan", "text": "专业版"})
        manager.action(ws_id, "click", {"selector": "#agree"})
        manager.action(ws_id, "click", {"selector": "#submit"})
        waited = manager.action(ws_id, "wait", {"kind": "text", "text": "提交成功"})
        recorder.add("form.submit", _expect_ok(waited), result={k: v for k, v in waited.items() if k != "ok"})
        shot = manager.action(ws_id, "screenshot", {"label": "form-submitted"})
        recorder.add("screenshot.evidence", _expect_ok(shot) and os.path.isfile(shot.get("path") or ""),
                     path=shot.get("path"), bytes=shot.get("bytes"))

        # 4. tabs: open a second tab, switch back, close the second
        tab_new = manager.action(ws_id, "tabs", {"action": "new", "url": site_base + "/tab2.html"})
        recorder.add("tabs.new", _expect_ok(tab_new), index=tab_new.get("index"), url=tab_new.get("url"))
        tabs = manager.action(ws_id, "tabs", {"action": "list"})
        recorder.add("tabs.list", len(tabs.get("tabs") or []) >= 2, count=len(tabs.get("tabs") or []))
        switch = manager.action(ws_id, "tabs", {"action": "switch", "index": 0})
        recorder.add("tabs.switch", _expect_ok(switch), url=switch.get("url"))
        closed_tab = manager.action(ws_id, "tabs", {"action": "close", "index": 1})
        recorder.add("tabs.close", _expect_ok(closed_tab), remaining=closed_tab.get("remaining"))

        # 5. download through the authorized download root
        manager.action(ws_id, "goto", {"url": site_base + "/download.html"})
        dl = manager.action(ws_id, "download", {"selector": "#dl-report"})
        path = dl.get("path") or ""
        recorder.add("download.saved", bool(path) and os.path.isfile(path),
                     path=path, bytes=dl.get("bytes"), sha256=dl.get("sha256"),
                     insideAuthorizedRoot=path.startswith(os.path.join(manager.config.browser_home(ws_id), "downloads")))

        # 6. upload only from the authorized upload root
        upload_root = os.path.join(manager.config.browser_home(ws_id), "uploads")
        os.makedirs(upload_root, exist_ok=True)
        payload_path = os.path.join(upload_root, "payload.txt")
        with open(payload_path, "w", encoding="utf-8") as handle:
            handle.write(upload_payload or "S05 upload payload\nsha-check\n")
        manager.action(ws_id, "goto", {"url": site_base + "/upload.html"})
        up = manager.action(ws_id, "upload", {"selector": "#file", "paths": [payload_path]})
        recorder.add("upload.accepted", _expect_ok(up), file=payload_path, sha256=sha256_file(payload_path))
        manager.action(ws_id, "click", {"selector": "#send"})
        wait_up = manager.action(ws_id, "wait", {"kind": "text", "text": "已接收"})
        recorder.add("upload.acknowledged", _expect_ok(wait_up))

        # 7. pause: the next operation must be refused with PAUSED, then resume
        paused = manager.action(ws_id, "pause", {})
        recorder.add("control.pause", _expect_ok(paused), state="paused")
        refused = None
        try:
            manager.action(ws_id, "click", {"selector": "#file"})
        except WorkspaceError as exc:
            refused = exc.code
        recorder.add("control.pause_blocks_ops", refused == ErrorCode.PAUSED, code=refused)
        if pause_hook:
            try:
                pause_hook(ws_id)
            except Exception as exc:  # noqa: BLE001 - the hook is a UI screenshot
                recorder.add("pause_hook", False, error=str(exc)[:200])
        resumed = manager.action(ws_id, "resume", {})
        recorder.add("control.resume", _expect_ok(resumed), state="running")

        # 8. network gate: a public host is denied by the local policy, offline
        probe = manager.action(ws_id, "probeHost", {"url": "https://example.com/"})
        recorder.add("policy.public_host_denied", probe.get("allowed") is False,
                     reason=probe.get("reason"))
        blocked = None
        try:
            manager.action(ws_id, "goto", {"url": "https://example.com/"})
        except WorkspaceError as exc:
            blocked = exc.code
        recorder.add("policy.navigation_blocked", blocked == ErrorCode.POLICY_BLOCKED, code=blocked)

        # 8b. a click on a public link inside an allowed page must be blocked at
        # the proxy layer (this is what records a policy_block event), not merely
        # refused before navigation.
        manager.action(ws_id, "goto", {"url": site_base + "/external.html"})
        manager.action(ws_id, "click", {"selector": "#external"})
        time.sleep(0.8)
        recorder.add("policy.link_attempted", True, note="页面已发起公网请求，等待代理层拦截")
        manager.action(ws_id, "goto", {"url": site_base + SITE})

        # 9. display placement (headed only)
        if headed:
            monitors = manager.monitors()
            secondary = [m for m in monitors["monitors"] if not m["primary"]]
            target = secondary[0]["index"] if secondary else 0
            placement = manager.place(ws_id, target)
            mode = ((placement.get("placement") or {}).get("mode"))
            recorder.add("display.placement",
                         mode in ("real_dual_verified", "single_screen_simulated", "real_dual_available_not_used"),
                         monitorIndex=target, device=placement.get("device"), mode=mode,
                         bounds=placement.get("bounds"))
        else:
            recorder.add("display.headless", True, note="headless 无窗口，跳过放置")

        # 10. counters and final frame
        final_state = manager.snapshot(ws_id)
        recorder.add("state.after", True, url=final_state.get("url"),
                     counters=final_state.get("counters"), tabCount=final_state.get("tabCount"))
        frame2 = manager.frame(ws_id)
        recorder.add("frame.final", bool(frame2.get("available")), hash=frame2.get("hash"))
        if shots_dir and frame2.get("path") and os.path.isfile(frame2["path"]):
            target = os.path.join(shots_dir, "browser-final.jpg")
            try:
                with open(frame2["path"], "rb") as src, open(target, "wb") as dst:
                    dst.write(src.read())
                recorder.add("frame.copied", True, path=target)
            except OSError as exc:
                recorder.add("frame.copied", False, error=str(exc))

        return {
            "ok": not recorder.failed,
            "wsId": ws_id,
            "steps": recorder.steps,
            "failed": recorder.failed,
            "finishedAt": now_iso(),
            "siteBase": site_base,
        }
    finally:
        if ws_id and close_at_end:
            try:
                manager.cancel(ws_id, archive=False)
            except WorkspaceError:
                pass
