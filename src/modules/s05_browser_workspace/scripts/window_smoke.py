"""Smoke test for the workspace window (no VM, local display only).

Starts the localhost panel, opens the S05 window on the preferred display,
verifies its real window rectangle, photographs the desktop region it occupies,
then closes it with WM_CLOSE and stops the panel.

Run: python scripts\\window_smoke.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agenthub_browser_workspace import monitors as monitors_mod  # noqa: E402
from agenthub_browser_workspace.config import load_config  # noqa: E402
from agenthub_browser_workspace.manager import WorkspaceManager  # noqa: E402
from agenthub_browser_workspace.service import WorkspaceService  # noqa: E402
from agenthub_browser_workspace.site import SiteServer  # noqa: E402
from agenthub_browser_workspace.window import TITLE_PREFIX, launch  # noqa: E402

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def capture_region(path: str, rect: dict) -> bool:
    script = (
        "Add-Type -AssemblyName System.Drawing;"
        "$bmp = New-Object System.Drawing.Bitmap({w},{h});"
        "$g = [System.Drawing.Graphics]::FromImage($bmp);"
        "$g.CopyFromScreen({x},{y},0,0,$bmp.Size);"
        "$bmp.Save('{p}',[System.Drawing.Imaging.ImageFormat]::Png);"
        "$g.Dispose(); $bmp.Dispose(); 'ok'"
    ).format(w=int(rect["width"]), h=int(rect["height"]), x=int(rect["x"]), y=int(rect["y"]),
             p=path.replace("\\", "\\\\"))
    try:
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25,
                              creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and os.path.isfile(path)


def main() -> int:
    config = load_config()
    config.ensure()
    manager = WorkspaceManager(config)
    service = WorkspaceService(manager, config.panel_host, config.panel_port, pair_seconds=300)
    service.start_background()
    monitor = manager.default_monitor()
    result = {"ok": False, "monitor": monitor}
    window = None
    site = SiteServer(config, config.site_port)
    ws = None
    try:
        base = site.start()
        ws = manager.open_workspace(project="window-smoke", mode="headless",
                                    url=base + "/index.html")
        result["workspace"] = ws["wsId"]
        window = launch(config, service.url, service.pair_token, monitor)
        time.sleep(2.0)
        windows = monitors_mod.list_windows(TITLE_PREFIX)
        shot = os.path.join(config.evidence_dir, "ui-window-%s.png" % time.strftime("%Y%m%d-%H%M%S"))
        placed = window.placement
        captured = False
        if windows:
            captured = capture_region(shot, windows[0]["bounds"])
        mode = (placed.get("placement") or {}).get("mode")
        result.update({
            "ok": bool(placed.get("onTarget")) and bool(windows),
            "window": window.to_dict(),
            "windowsFound": [{"title": w["title"], "pid": w["pid"], "bounds": w["bounds"]} for w in windows],
            "mode": mode,
            "onTarget": placed.get("onTarget"),
            "screenshot": shot if captured else None,
            "screenshotCaptured": captured,
        })
    finally:
        if window is not None:
            for found in monitors_mod.list_windows(TITLE_PREFIX):
                monitors_mod.close_window(found["hwnd"])
            time.sleep(1.2)
            result["windowClosedGracefully"] = not window.alive()
            window.close()
        if ws and manager.store.get(ws["wsId"]):
            manager.close_workspace(ws["wsId"])
        manager.shutdown()
        service.close()
        site.stop()
    out = os.path.join(config.evidence_dir, "ui-window-smoke.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps(dict(result, report=out), ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
