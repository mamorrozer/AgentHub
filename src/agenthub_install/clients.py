"""H07 client availability probe for the first-run wizard.

The wizard never enables a client silently: it records what it found, and when a
requested client is missing or cannot be confirmed it prints an explicit, actionable
message while keeping the offline Local demo working.

Only file existence / PATH lookup is used here. No credential, cookie or token file
is opened or parsed.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

CLIENT_LABELS = {
    "local": "Local 本地确定性执行",
    "codex": "Codex CLI",
    "antigravity": "Antigravity (agy)",
    "doubao": "豆包客户端",
}

# Status vocabulary
AVAILABLE = "AVAILABLE"
NOT_INSTALLED = "NOT_INSTALLED"
NOT_CONFIRMED = "NOT_CONFIRMED"
NO_NON_INTERACTIVE = "MANUAL_REQUIRED"


def _first_existing(candidates) -> str:
    for item in candidates:
        if not item:
            continue
        try:
            if Path(item).is_file():
                return str(item)
        except OSError:
            continue
    return ""


def _which(*names: str) -> str:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return ""


def probe_codex(root=None) -> dict:
    exe = _which("codex", "codex.cmd")
    if exe and _reject_runtime_shim(exe):
        exe = ""
    if not exe:
        return {"name": "codex", "status": NOT_INSTALLED, "executable": "",
                "detail": "未在 PATH 中找到 codex CLI。",
                "hint": "先安装官方 Codex CLI，并在本机终端执行一次登录；"
                        "AgentHub 不会代替你登录或购买额度。"}
    auth = Path(os.environ.get("USERPROFILE", "")) / ".codex" / "auth.json"
    logged_in = auth.is_file()
    return {"name": "codex", "status": AVAILABLE, "executable": exe,
            "logged_in_hint": logged_in,
            "detail": "已找到 codex CLI；登录状态提示=%s（不读取凭据内容）" % ("已登录" if logged_in else "未确认"),
            "hint": "" if logged_in else "如果尚未登录，请先在终端执行 codex 登录流程；"
                                        "再把 config/worker_policy.json 的 codex.enabled 设为 true。"}


def probe_antigravity(root=None) -> dict:
    env_exe = os.environ.get("AGENTHUB_AGY_EXE", "")
    candidates = [env_exe]
    if root:
        candidates.append(str(Path(root) / "tools" / "agy" / "bin" / "agy.exe"))
        candidates.append(str(Path(root) / "tools" / "agy" / "agy.exe"))
    exe = _first_existing(candidates) or _which("agy", "agy.exe")
    if not exe:
        return {"name": "antigravity", "status": NOT_INSTALLED, "executable": "",
                "detail": "未找到 agy.exe（本候选不随包分发 Antigravity）。",
                "hint": "自行安装官方 Antigravity CLI，然后设置 AGENTHUB_AGY_EXE 指向 agy.exe，"
                        "或放到 tools/agy/bin/agy.exe。默认额度门禁 antigravity.execute=0。"}
    return {"name": "antigravity", "status": AVAILABLE, "executable": exe,
            "detail": "已找到 agy.exe；仍需你本人在客户端内登录。",
            "hint": "把 config/quota_policy.json 的 antigravity.execute 从 0 调高前，"
                    "请确认你自己的订阅与额度。"}


def _reject_runtime_shim(path: str) -> bool:
    """Runtime/agent sandboxes ship CLI shims that are not the user's client."""
    low = (path or "").replace("/", "\\").lower()
    return any(marker in low for marker in ("sandbox_runtime", "\\user data\\doubao\\", ".workbuddy"))


def probe_doubao(root=None) -> dict:
    env_exe = os.environ.get("AGENTHUB_DOUBAO_EXE", "")
    local = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("PROGRAMFILES", "")
    candidates = [env_exe,
                  str(Path(local) / "Doubao" / "Doubao.exe") if local else "",
                  str(Path(local) / "Programs" / "Doubao" / "Doubao.exe") if local else "",
                  str(Path(program_files) / "Doubao" / "Doubao.exe") if program_files else ""]
    exe = ""
    if env_exe and Path(env_exe).is_file():
        exe = env_exe
    if not exe:
        exe = _first_existing([c for c in candidates if c and not _reject_runtime_shim(c)])
    if not exe:
        found = shutil.which("Doubao.exe")
        if found and not _reject_runtime_shim(found):
            exe = found
    if not exe:
        return {"name": "doubao", "status": NOT_CONFIRMED, "executable": "",
                "detail": "未能自动确认豆包客户端安装位置。",
                "hint": "如果你要用豆包客户端，请先安装并自行登录，再用 "
                        "set AGENTHUB_DOUBAO_EXE=<路径> 指定；否则保持默认 Local 离线演示。"}
    return {"name": "doubao", "status": AVAILABLE, "executable": exe,
            "detail": "已找到豆包客户端；登录与额度由你本人管理。",
            "hint": "AgentHub 不保存豆包账号凭据。"}


def probe_local(root=None) -> dict:
    return {"name": "local", "status": AVAILABLE, "executable": "",
            "detail": "Local 确定性执行无需账号与网络，是默认演示路径。", "hint": ""}


PROBES = {
    "local": probe_local,
    "codex": probe_codex,
    "antigravity": probe_antigravity,
    "doubao": probe_doubao,
}


def probe(name: str, root=None) -> dict:
    fn = PROBES.get((name or "local").lower())
    doc = fn(root) if fn else {"name": name, "status": NOT_CONFIRMED,
                               "detail": "未知客户端", "hint": "支持 local / codex / antigravity / doubao"}
    doc.setdefault("label", CLIENT_LABELS.get(doc.get("name"), doc.get("name")))
    return doc


def probe_all(root=None, names=None) -> dict:
    selected = names or list(PROBES)
    return {name: probe(name, root) for name in selected}


def warnings_for(client: str, root=None) -> list:
    """Explicit warning lines for a requested client that cannot be confirmed."""
    client = (client or "local").lower()
    if client == "local":
        return []
    doc = probe(client, root)
    if doc["status"] == AVAILABLE:
        return []
    return ["客户端 %s 当前不可用：%s" % (CLIENT_LABELS.get(client, client), doc.get("detail")),
            "提示：%s" % doc.get("hint"),
            "已保持纯 Local 离线配置；客户端可用后重新运行 wizard.cmd --client %s --force。" % client]
