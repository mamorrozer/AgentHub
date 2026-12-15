"""G06 clean-environment doctor: extends the shipped doctor without a UI."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from . import policy, venv_build

CREDENTIAL_NAMES = re.compile(r"(auth\.json|credentials|token\.json|cookies|id_rsa|\.netrc|client_secret)", re.I)


def _run_doctor(root: Path, python: str) -> dict:
    cli = root / "src" / "personal" / "cli.py"
    if not cli.is_file():
        cli = root / "personal" / "cli.py"
    if not cli.is_file():
        return {"ok": False, "error": "CLI_MISSING", "checks": []}
    proc = subprocess.run([python, "-B", "-X", "utf8", str(cli), "doctor", "--json"],
                          cwd=str(root), capture_output=True, text=True, timeout=180,
                          encoding="utf-8", errors="replace")
    text = proc.stdout.strip()
    try:
        doc = json.loads(text)
    except ValueError:
        return {"ok": False, "error": "DOCTOR_NOT_JSON", "stdout": text[-800:], "stderr": proc.stderr[-800:],
                "rc": proc.returncode}
    return {"ok": proc.returncode == 0, "rc": proc.returncode, "doc": doc,
            "checks": doc.get("checks") or []}


def _scan_credentials(root: Path, limit: int = 20) -> list[str]:
    hits = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if any(part in (".venv", "projects", "runs", ".git") for part in path.parts):
            continue
        if CREDENTIAL_NAMES.search(path.name) and not rel.endswith((".md", ".example", ".py")):
            hits.append(rel)
            if len(hits) >= limit:
                break
    return hits


def _config_state(root: Path) -> dict:
    config = root / "config.json"
    if not config.is_file():
        return {"present": False, "status": "WARN", "detail": "config.json 不存在；首次运行向导弹会生成",
                "effective_mode": "OFFLINE_BY_DEFAULT"}
    try:
        doc = json.loads(config.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        return {"present": True, "status": "FAIL", "detail": "JSON 解析失败: %s" % exc}
    agents = doc.get("agents") or []
    mode = str(doc.get("mode") or "").upper()
    online = any(a not in ("local",) for a in agents)
    return {"present": True, "status": "PASS", "mode": mode, "agents": agents,
            "online_agents": online,
            "effective_mode": "ONLINE" if online and mode != "OFFLINE" else "OFFLINE_BY_DEFAULT"}


def summarize_status(checks, *, config_present: bool, pending_first_run) -> tuple[str, str]:
    """Overall verdict and next step shared by doctor and installer.

    * any required FAIL -> FAIL
    * first-run data root not configured yet -> WARN + wizard guidance
    * otherwise PASS (first_run_config WARN alone is informational)
    """
    required = [c for c in checks if c["status"] == "FAIL" and c["name"] not in ("first_run_config",)]
    if required:
        status = "FAIL"
    elif pending_first_run:
        status = "WARN"
    else:
        status = "PASS"
    if not config_present:
        next_step = ("运行 wizard.cmd --data-root <程序目录之外的绝对路径> 完成首次配置，再 start.cmd"
                     if pending_first_run else "运行 wizard.cmd 生成 config.json，再 start.cmd")
    else:
        next_step = "start.cmd"
    return status, next_step


def doctor(root, *, python: str | None = None) -> dict:
    root = Path(root).resolve()
    checks = []
    if python is None:
        vpy = policy.venv_python(root)
        python = str(vpy) if vpy.is_file() else (policy.select()["chosen"] or {}).get("executable")
    checks.append({"name": "venv", "status": "PASS" if policy.venv_python(root).is_file() else "FAIL",
                   "detail": str(policy.venv_python(root))})
    venv = venv_build.verify_venv(root)
    checks.append({"name": "venv_provenance", "status": "PASS" if venv.get("ok") else "FAIL",
                   "detail": venv.get("error") or venv.get("marker", {}).get("base_family")})
    deps = venv_build.dependency_strategy(root)
    checks.append({"name": "dependencies",
                   "status": "PASS" if deps["ok"] and deps["strategy"] != "BLOCKED_SPLIT_BRAIN" else "FAIL",
                   "detail": deps["strategy"], "issues": deps["issues"]})
    config = _config_state(root)
    checks.append({"name": "first_run_config", "status": config["status"], "detail": config.get("detail") or config.get("effective_mode")})
    creds = _scan_credentials(root)
    checks.append({"name": "credential_leaks", "status": "FAIL" if creds else "PASS",
                   "detail": "发现疑似凭据文件" if creds else "未发现随包凭据", "files": creds})
    shipped = _run_doctor(root, python) if python else {"ok": False, "error": "NO_PYTHON"}
    pending_first_run: list[str] = []
    if shipped.get("error"):
        checks.append({"name": "shipped_doctor", "status": "FAIL", "detail": shipped.get("error")})
    else:
        missing_crypto = any(
            c.get("name") == "cryptography" and c.get("status") == "FAIL"
            for c in shipped.get("checks", []))
        for c in shipped.get("checks", []):
            if c.get("status") != "FAIL":
                continue
            if c.get("name") == "cryptography" and missing_crypto:
                c["optional"] = True
                c["detail"] = ("依赖缺失：引擎 Ed25519 签名与本地任务执行都需要 cryptography；"
                               "重跑 install.cmd 会用随包 wheels 离线安装。%s" % (c.get("detail") or ""))
            elif c.get("name") == "engine_cli" and missing_crypto \
                    and "cryptography" in str(c.get("detail") or "").lower():
                c["optional"] = True
                c["detail"] = ("依赖缺失：缺少 cryptography 时本地任务桥无法产出产物；"
                               "重跑 install.cmd（离线 wheels）后复检。%s" % (c.get("detail") or ""))
            elif (c.get("name") == "runtime_separation" and not config["present"]
                  and str(c.get("detail") or "").startswith("DATA_ROOT_UNSET")):
                # First run before the wizard: the data root is intentionally not
                # guessed.  This is "not configured yet" (WARN + wizard), never a
                # reason to call the whole environment FAIL.  If config.json DOES
                # exist while the data root is unset or unwritable, it stays FAIL.
                c["pending"] = "FIRST_RUN_DATA_ROOT"
                c["detail"] = ("首次运行尚未配置数据根（DATA_ROOT_UNSET）；"
                               "运行 wizard.cmd --data-root <程序目录之外的绝对路径>。原样：%s"
                               % (c.get("detail") or ""))
                pending_first_run.append("runtime_separation")
        fails = [c for c in shipped.get("checks", [])
                 if c.get("status") == "FAIL" and not c.get("optional") and not c.get("pending")]
        optional = [c for c in shipped.get("checks", [])
                    if c.get("status") == "FAIL" and c.get("optional") and not c.get("pending")]
        pending_names = [c.get("name") for c in shipped.get("checks", []) if c.get("pending")]
        if fails:
            shipped_check = {"name": "shipped_doctor", "status": "FAIL",
                             "detail": {"required": fails,
                                        "optional_missing": [c.get("name") for c in optional]}}
        elif pending_names:
            shipped_check = {"name": "shipped_doctor", "status": "WARN",
                             "pending": pending_names,
                             "code": "DATA_ROOT_UNSET",
                             "fix": "运行 wizard.cmd --data-root <程序目录之外的绝对路径> 完成首次配置",
                             "detail": {"required": "pass",
                                        "optional_missing": [c.get("name") for c in optional],
                                        "pending": pending_names}}
        else:
            shipped_check = {"name": "shipped_doctor", "status": "PASS",
                             "detail": {"required": "pass",
                                        "optional_missing": [c.get("name") for c in optional]}}
        checks.append(shipped_check)
    status, next_step = summarize_status(checks, config_present=bool(config["present"]),
                                         pending_first_run=pending_first_run)
    return {"schema": "agenthub.clean-doctor/1", "root": str(root), "python": python,
            "status": status, "checks": checks,
            "config": config, "dependencies": deps,
            "pending_first_run": pending_first_run,
            "next": next_step,
            "note": "不读取凭据内容；只按文件名判断是否随包"}
