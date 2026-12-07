"""G06 clean-environment acceptance: simulate first-time friends and verify install/run offline.

This is a simulation (no real second machine, no official Python on the test host). The report
states that explicitly; it never claims a real clean-VM validation.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
G06 = ROOT
SOURCE_DEFAULT = ROOT
IGNORE = shutil.ignore_patterns(".venv", ".git", "projects", "runs", "__pycache__", "*.pyc",
                                ".deps", "results", "node_modules", "_shots", ".agenthub_personal")
def _ignore(directory, names):
    base = set(IGNORE(directory, names))
    if (Path(directory).name.lower(), "state") == ("panel", "state") and "state" in names:
        base.add("state")
    return base
WORKBUDDY = ("workbuddy", ".workbuddy")
DEV_PATHS = ("d:\\agenthub\\product\\candidate", "agent_mode\\workspace", "\\lab\\agenthub")  # portability:ignore: detector pattern list
SYSTEM_PATH = [r"C:\Windows\System32", r"C:\Windows"]


PERSONAS = [
    {"id": "P1_python_codex", "client": "codex", "clients": ["codex"], "path_style": "ascii"},
    {"id": "P2_python_antigravity", "client": "antigravity", "clients": ["agy"], "path_style": "ascii"},
    {"id": "P3_local_only", "client": "local", "clients": [], "path_style": "ascii"},
    {"id": "P4_multi_client", "client": "multi", "clients": ["codex", "agy", "doubao"], "path_style": "ascii"},
    {"id": "P5_codex_expired", "client": "codex", "clients": ["codex_expired"], "path_style": "ascii"},
    {"id": "P6_chinese_path", "client": "multi", "clients": ["codex", "agy"], "path_style": "chinese"},
]

CODE_CLIENT = """@echo off
if /i "%~1"=="--version" echo {name} 0.999.0-sim
if /i "%~1"=="-V" echo {name} 0.999.0-sim
exit /b 0
"""
EXPIRED_CLIENT = """@echo off
if /i "%~1"=="--version" echo codex-cli 0.999.0-sim
echo subscription expired 1>&2
exit /b 3
"""


def _write_clients(bin_dir: Path, clients: list[str]) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in clients:
        if name == "codex_expired":
            (bin_dir / "codex.cmd").write_text(EXPIRED_CLIENT, encoding="utf-8")
        elif name == "agy":
            (bin_dir / "agy.cmd").write_text(CODE_CLIENT.format(name="agy"), encoding="utf-8")
        else:
            (bin_dir / name).with_suffix(".cmd").write_text(CODE_CLIENT.format(name=name), encoding="utf-8")


def _clean_env(base_python: str, bin_dir: Path) -> dict:
    keep = {}
    for key in ("SystemRoot", "SystemDrive", "TEMP", "TMP", "USERPROFILE", "COMSPEC",
                "PATHEXT", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "WINDIR"):
        if os.environ.get(key):
            keep[key] = os.environ[key]
    path_parts = [str(Path(base_python).parent)] + SYSTEM_PATH + [str(bin_dir)]
    keep.update({
        "PATH": ";".join(path_parts),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "AGENTHUB_OFFLINE": "1",
        "NO_COLOR": "1",
        "G06_SIMULATED": "1",
    })
    for key in list(os.environ):
        if key.upper().startswith(("AGENTHUB_", "PYTHON", "VIRTUAL_ENV", "CONDA_", "WORKBUDDY")):
            keep.pop(key, None)
    keep["PATH"] = ";".join(path_parts)
    return keep


def _run(argv, cwd: Path, env: dict, timeout: int = 300) -> dict:
    started = time.time()
    proc = subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True,
                          timeout=timeout, encoding="utf-8", errors="replace")
    return {"rc": proc.returncode, "stdout": proc.stdout[-4000:], "stderr": proc.stderr[-4000:],
            "seconds": round(time.time() - started, 2), "command": [str(x) for x in argv]}


def _scan_leaks(root: Path) -> dict:
    marker_paths, workbuddy_hits, dev_hits = [], [], []
    cfg = root / ".venv" / "pyvenv.cfg"
    if cfg.is_file():
        text = cfg.read_text(encoding="utf-8", errors="replace").lower()
        if any(marker in text for marker in WORKBUDDY):
            marker_paths.append("pyvenv.cfg:workbuddy")
        if any(marker in text for marker in DEV_PATHS):
            marker_paths.append("pyvenv.cfg:dev_path")
    scan_files = ["install.cmd", "doctor_clean.cmd", "wizard.cmd", "scripts/install_bootstrap.py",
                  "config.json", "start.cmd", "doctor.cmd"]
    for rel in scan_files:
        path = root / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            continue
        if any(marker in text for marker in WORKBUDDY):
            workbuddy_hits.append(rel)
        if any(marker in text for marker in DEV_PATHS):
            dev_hits.append(rel)
    return {"pyvenv": marker_paths, "workbuddy_mentions": workbuddy_hits[:10],
            "dev_path_mentions": dev_hits[:10]}


def _scan_credentials(root: Path) -> list[str]:
    hits = []
    for path in root.rglob("*"):
        if path.is_file() and path.name.lower() in ("auth.json", "credentials.json", "token.json",
                                                    ".netrc", "cookies.txt"):
            hits.append(path.relative_to(root).as_posix())
    return hits


def _overlay(root: Path) -> None:
    shutil.copy2(G06 / "scripts" / "install_clean.cmd", root / "install.cmd")
    shutil.copy2(G06 / "scripts" / "doctor_clean.cmd", root / "doctor_clean.cmd")
    shutil.copy2(G06 / "scripts" / "wizard.cmd", root / "wizard.cmd")
    shutil.copy2(G06 / "scripts" / "install_bootstrap.py", root / "scripts" / "install_bootstrap.py")
    dst = root / "src" / "agenthub_install"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(G06 / "src" / "agenthub_install", dst)


def _stage(source: Path, root: Path) -> None:
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(source, root, ignore=_ignore)
    _overlay(root)


def _doctor_json(run: dict) -> dict:
    text = (run.get("stdout") or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        return {}


def run_persona(persona: dict, source: Path, base_python: str, workspace: Path) -> dict:
    root = workspace / persona["id"] / ("中文 路径" if persona["path_style"] == "chinese" else "ascii") / "AgentHub"
    _stage(source, root)
    bin_dir = workspace / persona["id"] / "fake_clients"
    _write_clients(bin_dir, persona["clients"])
    data_dir = workspace / persona["id"] / "runtime"
    env = _clean_env(base_python, bin_dir)
    steps = {}
    steps["install"] = _run(["cmd", "/c", "install.cmd", "--python", base_python,
                             "--allow-bundled-python"], root, env, timeout=420)
    # wizard.cmd 是交互式的；验收直接调用 CLI，避免等待 stdin。
    venv_py = root / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        env2 = dict(env, PYTHONPATH=str(root / "src"))
        steps["wizard"] = _run([str(venv_py), "-B", "-X", "utf8", "-m", "agenthub_install.cli", "wizard",
                                "--root", str(root), "--client", persona["client"], "--mode", "offline"],
                               root, env2, timeout=120)
        steps["doctor"] = _run(["cmd", "/c", "doctor_clean.cmd"], root, env, timeout=180)
        steps["demo"] = _run([str(venv_py), "-B", "-X", "utf8", "scripts/demo_v14.py", "--no-browser"],
                             root, env2, timeout=240)
    else:
        steps["wizard"] = {"rc": 127, "stdout": "", "stderr": "venv missing"}
        steps["doctor"] = {"rc": 127, "stdout": "", "stderr": "venv missing"}
        steps["demo"] = {"rc": 127, "stdout": "", "stderr": "venv missing"}
    leak = _scan_leaks(root)
    creds = _scan_credentials(root)
    doctor_doc = _doctor_json(steps["doctor"])
    receipt = {}
    if (root / "first_run.receipt.json").is_file():
        try:
            receipt = json.loads((root / "first_run.receipt.json").read_text(encoding="utf-8"))
        except ValueError:
            receipt = {}
    config = {}
    if (root / "config.json").is_file():
        try:
            config = json.loads((root / "config.json").read_text(encoding="utf-8"))
        except ValueError:
            config = {}
    checks = {
        "install_rc0": steps["install"]["rc"] == 0,
        "venv_exists": venv_py.is_file(),
        "doctor_pass": doctor_doc.get("status") == "PASS",
        "wizard_rc0": steps["wizard"]["rc"] == 0,
        "demo_rc0": steps["demo"]["rc"] == 0,
        "config_offline": str(config.get("mode", "")).upper() == "PERSONAL_LOCAL"
        and config.get("agents") == ["local"],
        "preferred_client_recorded": receipt.get("preferred_client") == persona["client"],
        "no_workbuddy_in_pyvenv": not leak["pyvenv"],
        "no_credentials": not creds,
        "no_dev_path_leak": not leak["dev_path_mentions"],
        "venv_provenance": next((c.get("status") for c in (doctor_doc.get("checks") or [])
                                 if c.get("name") == "venv_provenance"), "MISSING") == "PASS",
    }
    ok = all(checks.values())
    return {"persona": persona["id"], "client": persona["client"], "root": str(root),
            "simulated": True, "checks": checks, "ok": ok,
            "steps": {k: {"rc": v["rc"], "seconds": v["seconds"]} for k, v in steps.items()},
            "doctor_status": doctor_doc.get("status"), "config_mode": config.get("mode"),
            "config_agents": config.get("agents"),
            "leaks": leak, "credentials": creds,
            "evidence": {"install_stdout": steps["install"]["stdout"][-800:],
                         "install_stderr": steps["install"]["stderr"][-800:],
                         "doctor_stdout": steps["doctor"]["stdout"][-1200:],
                         "demo_stdout": steps["demo"]["stdout"][-1200:],
                         "demo_stderr": steps["demo"]["stderr"][-1200:]}}


def run(source=None, base_python=None, personas=None, workspace=None) -> dict:
    source = Path(source or SOURCE_DEFAULT).resolve()
    base_python = str(base_python or sys.executable)
    workspace = Path(workspace or (G06 / "clean_env")).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    selected = [p for p in PERSONAS if not personas or p["id"] in personas]
    started = time.time()
    results = [run_persona(p, source, base_python, workspace) for p in selected]
    all_ok = all(r["ok"] for r in results)
    return {"schema": "agenthub.clean-acceptance/1",
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "environment": "SIMULATED_TEMP_DIR_CLEAN_PROCESS",
            "not_equal_to_real_new_machine": True,
            "source": str(source), "base_python": base_python,
            "official_python_available_on_test_host": False,
            "base_python_override": "--allow-bundled-python (simulation only)",
            "personas": results, "status": "PASS_SIMULATED" if all_ok else "FAIL",
            "seconds": round(time.time() - started, 2),
            "checks_evaluated": sum(len(r["checks"]) for r in results),
            "notes": [
                "本机没有官方 python.org 安装，验收用现有 3.13 解释器作为底座并显式允许，"
                "因此不等同真实新机器验证。",
                "行为了解：拒绝 WorkBuddy 解释器、拒绝复制开发机 venv、每次安装重建并记录 provenance。",
                "未复制任何账号/凭据；用户需自行登录官方客户端。",
            ]}


if __name__ == "__main__":
    doc = run()
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    raise SystemExit(0 if doc["status"].startswith("PASS") else 1)


