# -*- coding: utf-8 -*-
"""High-level desktop session over the allowlisted probe window.

Every call re-validates the window identity, records an audit line, and
verifies the effect from the probe's own JSON files — not from the driver's
return value alone.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from . import native, target
from .lock import DesktopLock


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DesktopSession:
    def __init__(self, token, out_dir, lock_path, *, owner="desktop_api",
                 driver=None, audit_file=None, wait_seconds=3.0):
        self.token = token
        self.out = Path(out_dir)
        self.lock = DesktopLock(lock_path, owner)
        self.driver = driver or native
        self.audit_file = Path(audit_file) if audit_file else self.out / "audit.jsonl"
        self.wait_seconds = float(wait_seconds)
        self.identity = None
        self._lock_held = False

    # -- audit -----------------------------------------------------------
    def audit(self, action, **values):
        line = dict(values, at=_now(), action=action, token=self.token)
        self.audit_file.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")

    # -- lifecycle -------------------------------------------------------
    def open(self):
        acquired, holder = self.lock.try_acquire()
        if not acquired:
            holder_owner = (holder or {}).get("owner") or "unknown"
            self.audit("lock_contended", holder=holder_owner)
            raise target.TargetError("LOCK_CONTENDED",
                                     "desktop lock is held by %s" % holder_owner)
        self._lock_held = True
        try:
            self.identity = target.identify(self.token, backend=self.driver)
        except target.TargetError:
            self.close()
            raise
        self.audit("open", hwnd=self.identity["hwnd"], pid=self.identity["pid"])
        return self.identity

    def close(self):
        if self._lock_held:
            self.lock.release()
            self._lock_held = False
            self.audit("close")

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    # -- controls --------------------------------------------------------
    def _children(self):
        target.validate_identity(self.identity, backend=self.driver)
        return self.driver.list_children(self.identity["hwnd"])

    def find_edit(self):
        for child in self._children():
            if "EDIT" in str(child.get("class") or "").upper():
                return child
        raise target.TargetError("CONTROL_NOT_FOUND", "edit control not found")

    def find_button(self, text="Confirm"):
        for child in self._children():
            if ("BUTTON" in str(child.get("class") or "").upper()
                    and str(child.get("text") or "").strip() == text):
                return child
        raise target.TargetError("CONTROL_NOT_FOUND", "button %r not found" % text)

    # -- actions ---------------------------------------------------------
    def type_text(self, text):
        edit = self.find_edit()
        target.validate_identity(self.identity, backend=self.driver)
        try:
            count = self.driver.post_text(edit["hwnd"], text)
        except Exception as exc:  # native DesktopApiError
            self.audit("type_failed", error=str(exc))
            raise target.TargetError("INPUT_FAILED", "post_text failed: %s" % exc)
        self.audit("type", chars=count, control_hwnd=edit["hwnd"])
        observed = self.wait_typed(text)
        if observed != text:
            raise target.TargetError("VERIFY_FAILED",
                                     "typed text %r != expected %r" % (observed, text))
        return {"typed": observed, "chars": count}

    def press_confirm(self):
        button = self.find_button()
        target.validate_identity(self.identity, backend=self.driver)
        try:
            self.driver.click_button(button["hwnd"])
        except Exception as exc:
            self.audit("click_failed", error=str(exc))
            raise target.TargetError("INPUT_FAILED", "click_button failed: %s" % exc)
        self.audit("click_confirm", control_hwnd=button["hwnd"])
        result = self.wait_result()
        if int(result.get("presses") or 0) < 1:
            raise target.TargetError("VERIFY_FAILED", "result file shows no press")
        return result

    def screenshot(self, name="window.bmp"):
        target.validate_identity(self.identity, backend=self.driver)
        path = self.out / name
        try:
            info = self.driver.screenshot(self.identity["hwnd"], path)
        except Exception as exc:
            self.audit("screenshot_failed", error=str(exc))
            raise target.TargetError("SCREENSHOT_FAILED", "screenshot failed: %s" % exc)
        if not Path(info["path"]).is_file() or info.get("bytes", 0) < 1024:
            raise target.TargetError("SCREENSHOT_FAILED", "screenshot file is empty")
        self.audit("screenshot", path=info["path"], width=info["width"],
                   height=info["height"], bytes=info["bytes"])
        return info

    # -- verification ----------------------------------------------------
    def _read_json(self, name):
        path = self.out / name
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None

    def wait_state(self, key=None):
        deadline = time.time() + self.wait_seconds
        while time.time() <= deadline:
            state = self._read_json("state.json")
            if state is not None:
                return state.get(key) if key else state
            time.sleep(0.05)
        return None

    def wait_typed(self, expected):
        """Poll until the probe reports the full text (WM_CHAR is asynchronous)."""
        deadline = time.time() + self.wait_seconds
        observed = None
        while time.time() <= deadline:
            state = self._read_json("state.json")
            if state is not None:
                observed = state.get("typed")
                if observed == expected:
                    return observed
            time.sleep(0.05)
        return observed

    def wait_result(self):
        deadline = time.time() + self.wait_seconds
        while time.time() <= deadline:
            result = self._read_json("result.json")
            if result is not None:
                return result
            time.sleep(0.05)
        raise target.TargetError("VERIFY_FAILED", "result.json was not written")
