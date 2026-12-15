"""G06 venv builder + dependency strategy (venv is authoritative; .deps is legacy vendored only)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import policy

WORKBUDDY_OR_DEV = re.compile(r"(workbuddy|\.workbuddy|\\lab\\agenthub|\\product\\candidate|agent_mode\\workspace)", re.I)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_lock(path: Path) -> dict:
    pins = {}
    target_python = "UNKNOWN"
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.lower().startswith("#"):
            if "target python" in line.lower():
                match = re.search(r"(\d+\.\d+(?:\.\d+)?)", line)
                if match:
                    target_python = match.group(1)
            continue
        head = line.split("#", 1)[0].strip()
        if "==" in head:
            name, version = head.split("==", 1)
            pins[name.strip().lower()] = version.strip()
    return {"pins": pins, "target_python_hint": target_python, "sha256": sha256(path)}


def installed_versions(site_root: Path) -> dict:
    out = {}
    if not site_root or not Path(site_root).is_dir():
        return out
    for entry in Path(site_root).glob("*.dist-info"):
        stem = entry.name[:-len(".dist-info")] if entry.name.endswith(".dist-info") else entry.name
        parts = stem.split("-")
        if len(parts) >= 2:
            name = "-".join(parts[:-1])
            out[name.lower().replace("_", "-")] = parts[-1]
    return out


def site_packages(venv: Path) -> Path:
    return venv / "Lib" / "site-packages"


def dependency_strategy(root, lock_path=None) -> dict:
    root = Path(root).resolve()
    lock = parse_lock(lock_path or root / "requirements.lock") if (lock_path or root / "requirements.lock").is_file() else {"pins": {}, "sha256": ""}
    venv_root = root / ".venv"
    venv_pkgs = installed_versions(site_packages(venv_root)) if venv_root.is_dir() else {}
    deps_dir = root / "adapters" / "client_integration" / ".deps"
    if not deps_dir.is_dir():
        deps_dir = root / "client_integration" / ".deps"
    deps_pkgs = installed_versions(deps_dir) if deps_dir.is_dir() else {}
    issues = []
    if venv_pkgs and deps_pkgs:
        for name in sorted(set(venv_pkgs) & set(deps_pkgs)):
            version = venv_pkgs[name]
            if version != deps_pkgs[name]:
                issues.append({"code": "E_DEP_SPLIT_BRAIN", "package": name,
                               "venv": version, "deps": deps_pkgs[name]})
        if not issues:
            issues.append({"code": "W_DUPLICATE_VENDORED_DEPS", "detail": ".deps 与 venv 版本一致但重复",
                           "packages": sorted(set(venv_pkgs) & set(deps_pkgs))})
    elif deps_pkgs and not venv_pkgs:
        issues.append({"code": "W_LEGACY_DEPS_ONLY", "detail": "未发现 venv 包；运行将依赖 .deps 旧副本",
                       "packages": sorted(deps_pkgs)})
    for name, wanted in lock.get("pins", {}).items():
        actual = venv_pkgs.get(name)
        if actual is None and deps_pkgs.get(name) is None:
            issues.append({"code": "W_LOCK_PACKAGE_MISSING", "package": name, "expected": wanted})
        elif actual is not None and actual != wanted:
            issues.append({"code": "E_LOCK_VERSION_MISMATCH", "package": name,
                           "expected": wanted, "actual": actual})
    strategy = "VENV_AUTHORITATIVE"
    if not venv_pkgs and deps_pkgs:
        strategy = "LEGACY_DEPS_FALLBACK"
    if any(i["code"] == "E_DEP_SPLIT_BRAIN" for i in issues):
        strategy = "BLOCKED_SPLIT_BRAIN"
    return {"schema": "agenthub.dependencies/1", "root": str(root), "strategy": strategy,
            "lock": {"sha256": lock.get("sha256"), "pins": lock.get("pins", {}),
                     "target_python_hint": lock.get("target_python_hint")},
            "venv_packages": venv_pkgs, "deps_packages": deps_pkgs,
            "issues": issues, "ok": not any(i["code"].startswith("E_") for i in issues),
            "rules": [
                "运行时只认 .venv；.deps 仅作历史内嵌副本，绝不与 venv 同时处于优先路径",
                "lock 中的 pin 必须与运行时版本一致；离线无法安装时只允许标记可选包缺失",
                "禁止把开发机 .venv 复制给用户；安装时按本机官方 Python 重建",
            ]}


def sanitize_venv_cfg(root: Path, base_executable: str) -> dict:
    cfg = root / ".venv" / "pyvenv.cfg"
    if not cfg.is_file():
        return {"ok": False, "error": "PYVENV_MISSING"}
    text = cfg.read_text(encoding="utf-8", errors="replace")
    if not WORKBUDDY_OR_DEV.search(text):
        return {"ok": True, "changed": False, "reason": "NO_DEV_OR_WORKBUDDY_PATHS"}
    base_prefix = str(Path(base_executable).resolve().parent)
    keep = []
    for line in text.splitlines():
        key = line.split("=", 1)[0].strip().lower()
        if key in {"home", "executable", "command", "base-executable", "base-prefix"}:
            continue
        if WORKBUDDY_OR_DEV.search(line):
            continue
        keep.append(line)
    keep += ["home = %s" % base_prefix, "command = python -m venv .venv"]
    cfg.write_text("\n".join(keep) + "\n", encoding="utf-8")
    return {"ok": True, "changed": True, "home": base_prefix}


def record(root, chosen: dict) -> dict:
    """Record provenance for a venv created outside this tool (install_clean.cmd)."""
    root = Path(root).resolve()
    vpy = policy.venv_python(root)
    if not vpy.is_file():
        return {"ok": False, "error": "VENV_PYTHON_MISSING", "path": str(vpy)}
    sanitized = sanitize_venv_cfg(root, chosen["executable"])
    check = subprocess.run([str(vpy), "-c", "import sys,json;print(json.dumps({'version':sys.version.split()[0],'prefix':sys.prefix}))"],
                           capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
    marker = {"schema": "agenthub.venv-provenance/1", "base_executable": chosen.get("executable"),
              "base_version": chosen.get("version"), "base_family": chosen.get("family"),
              "base_source": chosen.get("source"), "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "simulated": bool(chosen.get("simulated")),
              "python": json.loads(check.stdout.strip().splitlines()[-1]) if check.returncode == 0 else {}}
    policy.venv_marker(root).write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": check.returncode == 0, "marker": marker, "sanitized": sanitized,
            "venv_python": str(vpy), "stderr": "" if check.returncode == 0 else check.stderr[-600:]}


def build(root, chosen: dict, *, recreate: bool = True, timeout: int = 300) -> dict:
    root = Path(root).resolve()
    if not chosen or not chosen.get("executable"):
        return {"ok": False, "error": "NO_BASE_INTERPRETER"}
    base = chosen["executable"]
    if not Path(base).is_file():
        return {"ok": False, "error": "BASE_NOT_FOUND:%s" % base}
    venv = root / ".venv"
    vpy = policy.venv_python(root)
    actions = []
    if venv.exists():
        if policy.venv_matches(root, chosen) and vpy.is_file() and not recreate:
            actions.append("REUSE_MATCHING_VENV")
        else:
            quarantine = root / (".venv.previous-%s" % time.strftime("%Y%m%d%H%M%S"))
            try:
                venv.rename(quarantine)
                actions.append("QUARANTINE_OLD_VENV:%s" % quarantine.name)
            except OSError as exc:
                return {"ok": False, "error": "VENV_BUSY:%s" % exc, "actions": actions}
    proc = subprocess.run([base, "-m", "venv", str(venv)], capture_output=True, text=True,
                          timeout=timeout, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        return {"ok": False, "error": "VENV_CREATE_FAILED", "stderr": (proc.stderr or "")[-1200:],
                "actions": actions}
    actions.append("CREATED_VENV")
    if not vpy.is_file():
        return {"ok": False, "error": "VENV_PYTHON_MISSING", "path": str(vpy), "actions": actions}
    sanitized = sanitize_venv_cfg(root, base)
    if sanitized.get("changed"):
        actions.append("SANITIZED_PYVENV_CFG")
    # Ensure .venv automatically resolves repo root, src/, and adapters/*/src
    sp = site_packages(venv)
    if sp.is_dir():
        pth_entries = [
            str(root),
            str(root / "src"),
            str(root / "src" / "integration" / "l04_collab"),
            str(root / "adapters" / "client_integration" / "src"),
            str(root / "adapters" / "antigravity" / "src"),
        ]
        (sp / "agenthub_paths.pth").write_text("\n".join(pth_entries) + "\n", encoding="utf-8")
        actions.append("WROTE_AGENTHUB_PATHS_PTH")
    check = subprocess.run([str(vpy), "-c", "import sys,json;print(json.dumps({'version':sys.version.split()[0],'prefix':sys.prefix}))"],
                           capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
    marker = {"schema": "agenthub.venv-provenance/1", "base_executable": chosen.get("executable"),
              "base_version": chosen.get("version"), "base_family": chosen.get("family"),
              "base_source": chosen.get("source"), "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "simulated": bool(chosen.get("simulated")), "python": json.loads(check.stdout.strip().splitlines()[-1]) if check.returncode == 0 else {}}
    policy.venv_marker(root).write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "actions": actions, "marker": marker, "sanitized": sanitized,
            "venv_python": str(vpy), "errors": [] if check.returncode == 0 else [check.stderr[-500:]]}


def verify_venv(root) -> dict:
    vpy = policy.venv_python(root)
    marker = policy.read_marker(root)
    if not vpy.is_file():
        return {"ok": False, "error": "VENV_MISSING"}
    if not marker:
        return {"ok": False, "error": "VENV_PROVENANCE_MISSING",
                "hint": "venv 可能是从开发机复制的；请运行 install 重建"}
    if marker.get("base_family") in ("WORKBUDDY_BUNDLED", "DEVELOPER_WORKSPACE",
                                     "AGENT_RUNTIME_BUNDLED") and not marker.get("simulated"):
        return {"ok": False, "error": "VENV_BASED_ON_UNSUPPORTED_INTERPRETER",
                "family": marker.get("base_family")}
    cfg = (Path(root) / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
    bad = WORKBUDDY_OR_DEV.search(cfg)
    if bad:
        return {"ok": False, "error": "PYVENV_REFERENCES_DEV_OR_WORKBUDDY", "match": bad.group(0)}
    return {"ok": True, "marker": marker, "venv_python": str(vpy)}
