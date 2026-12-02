# -*- coding: utf-8 -*-
"""Target allowlist for the desktop API.

Only a window created by ``probe_window.ps1`` for this run may be driven:

* exact title ``AgentHub CU Probe [<token>]``;
* token must be 4-32 chars of ``A-Z a-z 0-9 _ -``;
* window class must be a WinForms class;
* owning process must be alive;
* titles containing competition/real-application fragments are always rejected
  (ETest / CST / 竞赛 etc.), even if someone fakes the prefix.
"""

from __future__ import annotations

import re

from . import native

PREFIX = "AgentHub CU Probe ["
TITLE_RE = re.compile(r"^AgentHub CU Probe \[([A-Za-z0-9_-]{4,32})\]$")
FORBIDDEN_FRAGMENTS = ("etest", "cst", "竞赛", "exam", "考试", "比赛")


class TargetError(RuntimeError):
    def __init__(self, code, detail, **extra):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.extra = extra


def token_from_title(title):
    match = TITLE_RE.match(str(title or ""))
    return match.group(1) if match else None


def reject_reason(window, *, backend=None):
    """Return ``None`` when the window is drivable, else a reason code."""
    backend = backend or native
    title = str(window.get("title") or "")
    lowered = title.lower()
    if any(fragment in lowered for fragment in FORBIDDEN_FRAGMENTS):
        return "FORBIDDEN_TARGET"
    if token_from_title(title) is None:
        return "TITLE_NOT_ALLOWLISTED"
    if not str(window.get("class") or "").startswith("WindowsForms10"):
        return "CLASS_NOT_ALLOWLISTED"
    if not window.get("hwnd") or not window.get("pid"):
        return "IDENTITY_INCOMPLETE"
    if not backend.process_alive(int(window["pid"])):
        return "OWNER_PROCESS_NOT_ALIVE"
    return None


def list_candidates(token, *, backend=None):
    backend = backend or native
    matches = []
    for window in backend.list_windows():
        if token_from_title(window.get("title")) != token:
            continue
        window = dict(window)
        window["class"] = backend.get_class(window["hwnd"])
        matches.append(window)
    return matches


def identify(token, *, backend=None):
    """Find exactly one allowlisted window for ``token`` or raise TargetError."""
    backend = backend or native
    candidates = list_candidates(token, backend=backend)
    if not candidates:
        raise TargetError("TARGET_NOT_FOUND",
                          "no window titled %s%s]" % (PREFIX, token), token=token)
    if len(candidates) > 1:
        raise TargetError("TARGET_AMBIGUOUS",
                          "multiple windows match token %s" % token,
                          token=token, hwnds=[c["hwnd"] for c in candidates])
    window = candidates[0]
    if not backend.is_window(window["hwnd"]):
        raise TargetError("WINDOW_CLOSED", "window disappeared during discovery",
                          token=token, hwnd=window["hwnd"])
    reason = reject_reason(window, backend=backend)
    if reason:
        raise TargetError(reason, "window rejected by allowlist: %s" % reason,
                          token=token, window=window)
    return {"hwnd": int(window["hwnd"]), "title": window["title"],
            "pid": int(window["pid"]), "class": window["class"],
            "token": token}


def validate_identity(identity, *, backend=None):
    """Re-check the target right before each input/capture."""
    backend = backend or native
    hwnd = int(identity.get("hwnd") or 0)
    if not backend.is_window(hwnd):
        raise TargetError("WINDOW_CLOSED", "target window no longer exists",
                          hwnd=hwnd)
    if backend.window_pid(hwnd) != int(identity.get("pid") or -1):
        raise TargetError("IDENTITY_MISMATCH", "pid changed for the same hwnd",
                          hwnd=hwnd)
    title = None
    for window in backend.list_windows():
        if int(window.get("hwnd") or 0) == hwnd:
            title = window.get("title")
            break
    if title != identity.get("title"):
        raise TargetError("IDENTITY_MISMATCH", "window title changed",
                          hwnd=hwnd, expected=identity.get("title"), actual=title)
    if not backend.process_alive(int(identity["pid"])):
        raise TargetError("OWNER_PROCESS_NOT_ALIVE", "owning process exited",
                          pid=identity.get("pid"))
    return True
