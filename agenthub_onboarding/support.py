# -*- coding: utf-8 -*-
"""Interpreter support matrix and discovery.

Only CPython 3.12 is *verified*: the offline wheel set in this package is
cp312/cp311-abi3 + py3-none, and every real install recorded for v0.4.2 ran on
3.12.x.  Python 3.13 is reported as UNVERIFIED and is refused unless the caller
explicitly opts in; the product text must never claim 3.13 support.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

VERIFIED = "VERIFIED"
UNVERIFIED = "UNVERIFIED"
UNSUPPORTED = "UNSUPPORTED"

MATRIX = {
    "3.12": {
        "state": VERIFIED,
        "detail": "当前离线包的 wheels 为 cp312/cp311-abi3，v0.4.2 的全部安装实测均在 3.12.x 上完成",
        "gate": "allow",
    },
    "3.13": {
        "state": UNVERIFIED,
        "detail": "未在 3.13 上验证（wheel 标签与运行时都未实测）；本包不宣称兼容",
        "gate": "override",
    },
}
DEFAULT_UNSUPPORTED = {
    "state": UNSUPPORTED,
    "detail": "不在支持矩阵内；离线 wheels 不覆盖该解释器",
    "gate": "refuse",
}


def normalize(version: str) -> str:
    parts = str(version or "").split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else str(version or "")


def classify(version: str) -> dict:
    key = normalize(version)
    doc = dict(MATRIX.get(key) or DEFAULT_UNSUPPORTED)
    doc.update({"python": str(version), "series": key, "verified": doc["state"] == VERIFIED})
    return doc


def _probe(exe: str) -> dict:
    try:
        out = subprocess.run([exe, "-c", "import sys,json;print(json.dumps({'v':sys.version.split()[0],'exe':sys.executable,'prefix':sys.prefix}))"],
                             capture_output=True, text=True, timeout=30,
                             encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "executable": exe, "error": "%s: %s" % (type(exc).__name__, exc)}
    if out.returncode != 0:
        return {"ok": False, "executable": exe, "error": (out.stderr or "").strip()[-300:]}
    try:
        doc = json.loads((out.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "executable": exe, "error": "unparsable probe output"}
    doc["ok"] = True
    doc["support"] = classify(doc.get("v"))
    return doc


def family_of(exe: str, root: Path | None = None) -> str:
    """Reuse the shipped policy probe so sandbox/dev interpreters are rejected."""
    try:
        from agenthub_install import policy  # noqa: WPS433
    except Exception:  # noqa: BLE001
        return "UNKNOWN"
    try:
        info = policy.probe(exe)
    except Exception:  # noqa: BLE001
        return "UNKNOWN"
    return str(info.get("family") or "UNKNOWN")


BAD_FAMILIES = {"WORKBUDDY_BUNDLED", "DEVELOPER_WORKSPACE", "AGENT_RUNTIME_BUNDLED"}


def candidates(root: Path) -> list[str]:
    seen, out = set(), []
    def add(value):
        if not value:
            return
        text = str(value).strip().strip('"')
        if not text:
            return
        key = text.lower()
        if key in seen:
            return
        if Path(text).is_file():
            seen.add(key)
            out.append(text)
    add(os.environ.get("AGENTHUB_PYTHON"))
    add(getattr(sys, "_base_executable", sys.executable))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        add(str(Path(local) / "Programs" / "Python" / "Python312" / "python.exe"))
        add(str(Path(local) / "Programs" / "Python" / "Python313" / "python.exe"))
        add(str(Path(local) / "Programs" / "Python" / "Python314" / "python.exe"))
    for name in ("py", "python", "python3"):
        found = shutil.which(name)
        if found:
            add(found)
    return out


def discover(root: Path | None = None, prefer: str | None = None) -> dict:
    """Probe every candidate and return the best verified 3.12 interpreter."""
    rows = []
    explicit = None
    for exe in ([prefer] if prefer else []) + candidates(root):
        if not exe:
            continue
        info = _probe(exe)
        if info.get("ok"):
            info["family"] = family_of(exe, root)
        if prefer and exe == prefer:
            explicit = info
        rows.append(info)
    verified = [r for r in rows if r.get("ok") and r.get("support", {}).get("state") == VERIFIED
                and r.get("family") not in BAD_FAMILIES]
    unverified = [r for r in rows if r.get("ok") and r.get("support", {}).get("state") == UNVERIFIED]
    return {"schema": "agenthub.onboarding.interpreter/1",
            "candidates": rows, "verified": verified[0] if verified else None,
            "unverified": unverified[0] if unverified else None,
            "explicit": explicit,
            "running": {"v": sys.version.split()[0], "exe": sys.executable,
                        "support": classify(sys.version.split()[0])}}


def gate(info: dict | None, *, allow_unverified: bool = False) -> dict:
    """Decide whether an interpreter may build the venv."""
    if not info or not info.get("ok"):
        return {"ok": False, "code": "E_PYTHON_MISSING",
                "message": "未找到可用解释器。请安装官方 CPython 3.12.x，或设置 AGENTHUB_PYTHON。",
                "fix": "安装 python.org 3.12 并勾选 Add python.exe to PATH，然后重开命令行。"}
    support = info.get("support") or classify(info.get("v"))
    family = info.get("family") or ""
    if family in BAD_FAMILIES:
        return {"ok": False, "code": "E_PYTHON_SANDBOX",
                "message": "解释器来自沙箱/开发工作区（%s），不是用户自己的官方安装：%s" % (family, info.get("exe") or info.get("executable")),
                "fix": "改用 python.org 安装的 3.12.x；不要复用他人的 .venv 或运行时内置解释器。"}
    if support["state"] == VERIFIED:
        return {"ok": True, "code": "OK_VERIFIED", "support": support}
    if support["state"] == UNVERIFIED and allow_unverified:
        return {"ok": True, "code": "W_PYTHON_UNVERIFIED", "support": support,
                "warning": "Python %s 不在实测范围内（未验证）；继续安装属于显式覆盖，结果不作兼容承诺。" % info.get("v")}
    if support["state"] == UNVERIFIED:
        return {"ok": False, "code": "E_PYTHON_UNVERIFIED",
                "message": "Python %s 未在当前离线包中验证（wheel 标签为 cp312）。本版本只承诺 3.12.x。" % info.get("v"),
                "fix": "安装官方 CPython 3.12.x；确需尝试时显式加 --allow-unverified-python，并在诊断中保留该记录。"}
    return {"ok": False, "code": "E_PYTHON_UNSUPPORTED",
            "message": "Python %s 不在支持矩阵内；离线 wheels 不覆盖。" % info.get("v"),
            "fix": "安装官方 CPython 3.12.x。"}
