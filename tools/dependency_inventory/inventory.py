# -*- coding: utf-8 -*-
"""Build a deterministic dependency/component manifest for publisher review."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .scan import local_modules, scan_requirements, scan_source, scan_vendored

IMPORT_TO_DIST = {
    "cryptography": "cryptography",
    "cffi": "cffi",
    "_cffi_backend": "cffi",
    "pycparser": "pycparser",
    "yaml": "PyYAML",
    "PIL": "Pillow",
    "numpy": "numpy",
    "requests": "requests",
    "dateutil": "python-dateutil",
    "pydantic": "pydantic",
    "setuptools": "setuptools",
    "typing_extensions": "typing_extensions",
    "bcrypt": "bcrypt",
}

LEGACY_STDLIB = {"distutils", "imp", "thread", "dummy_thread", "cStringIO",
                 "StringIO", "urllib2"}  # removed/renamed stdlib names in old code

LICENSES = {
    "cryptography": "Apache-2.0 OR BSD-3-Clause",
    "cffi": "MIT-0",
    "pycparser": "BSD-3-Clause",
    "PyYAML": "MIT",
    "Pillow": "HPND",
    "numpy": "BSD-3-Clause",
    "requests": "Apache-2.0",
    "python-dateutil": "Apache-2.0 OR BSD-3-Clause",
    "pydantic": "MIT",
}

CLIENTS = (
    {"command": "codex", "name": "Codex CLI", "license": "Apache-2.0",
     "redistribution": "USER_INSTALLED", "url": "https://github.com/openai/codex",
     "use_which": True},
    {"command": "doubao", "name": "豆包客户端/CLI", "license": "PROPRIETARY",
     "redistribution": "PROPRIETARY_NOT_REDISTRIBUTABLE",
     "url": "https://www.doubao.com/", "use_which": False,
     "candidates": [r"%LOCALAPPDATA%\doubao_cli\app\current\doubao.exe"]},
    {"command": "workbuddy", "name": "WorkBuddy", "license": "TO_CONFIRM",
     "redistribution": "PROPRIETARY_NOT_REDISTRIBUTABLE", "url": "TO_CONFIRM",
     "use_which": False, "probe_gui": False,
     "candidates": [r"%LOCALAPPDATA%\Programs\WorkBuddy\WorkBuddy.exe"]},
    {"command": "agy", "name": "Antigravity CLI", "license": "PROPRIETARY",
     "redistribution": "PROPRIETARY_NOT_REDISTRIBUTABLE",
     "url": "https://antigravity.google/", "use_which": True},
    {"command": "node", "name": "Node.js", "license": "MIT",
     "redistribution": "USER_INSTALLED", "url": "https://nodejs.org/",
     "use_which": True},
    {"command": "pwsh", "name": "PowerShell", "license": "MIT",
     "redistribution": "USER_INSTALLED",
     "url": "https://github.com/PowerShell/PowerShell", "use_which": True},
)

PROBE = (
    "import json,importlib.metadata as m,sys\n"
    "names=json.loads(sys.argv[1])\n"
    "out={}\n"
    "for n in names:\n"
    "    try: out[n]=m.version(n)\n"
    "    except Exception: out[n]=None\n"
    "print(json.dumps({'version':sys.version.split()[0],'base':sys.base_prefix,"
    "'installed':out},sort_keys=True))\n"
)

PATH_USER = re.compile(r"[A-Za-z]:\\Users\\[^\\\"']+")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TOKEN = re.compile(r"(sk-|gh[pousr]_|AKIA)[A-Za-z0-9_-]{8,}")


def clean(value):
    text = str(value)
    text = PATH_USER.sub("<USER>", text)
    text = EMAIL.sub("<EMAIL>", text)
    text = TOKEN.sub("<REDACTED>", text)
    return text


def _sha256(path):
    if not path or not Path(path).is_file():
        return None
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def probe_python(python_exe=None, names=None):
    """Ask the *target* interpreter what it has; never imports project code."""
    names = sorted(names or [])
    if python_exe:
        argv = [str(python_exe), "-c", PROBE, json.dumps(names)]
    else:
        argv = [sys.executable, "-c", PROBE, json.dumps(names)]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              errors="replace", timeout=15)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        return {"status": "UNKNOWN", "reason": type(exc).__name__,
                "version": None, "installed": {name: None for name in names}}
    return {
        "status": "OK",
        "version": payload["version"],
        "base": clean(payload["base"]),
        "installed": {name: payload["installed"].get(name) for name in names},
    }


def inspect_venv(cfg_path, runtime_version):
    path = Path(cfg_path) if cfg_path else None
    if not path or not path.is_file():
        return {"status": "NOT_FOUND"}
    values = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    home = values.get("home", "")
    executable = values.get("executable", "")
    declared = values.get("version", "")
    issues = []
    if home and executable and clean(home) != clean(executable):
        issues.append("BASE_EXECUTABLE_MISMATCH")
    if declared and runtime_version and declared != runtime_version:
        issues.append("BASE_VERSION_MISMATCH")
    home_version = re.search(r"(\d+\.\d+\.\d+)", home)
    if home_version and runtime_version and home_version.group(1) != runtime_version:
        issues.append("HOME_VERSION_MISMATCH")
    return {
        "status": "PRESENT",
        "declared_version": declared or None,
        "home_version": home_version.group(1) if home_version else None,
        "home_executable": clean(Path(home).name) if home else None,
        "executable_name": clean(Path(executable).name) if executable else None,
        "include_system_site_packages":
            values.get("include-system-site-packages", "").lower() == "true",
        "runtime_version": runtime_version,
        "issues": issues,
        "consistent": not issues,
    }


def _expand(candidate):
    return os.path.expandvars(candidate)


def _find_client(spec):
    found = None
    for candidate in spec.get("candidates", []):
        path = _expand(candidate)
        if Path(path).is_file():
            found = path
            break
    if not found and spec.get("use_which"):
        found = shutil.which(spec["command"])
    return found


def _client_rows():
    rows = []
    for spec in CLIENTS:
        found = _find_client(spec)
        row = {"name": spec["name"], "command": spec["command"],
               "found": bool(found), "license": spec["license"],
               "redistribution": spec["redistribution"],
               "official_url": spec["url"], "version": None}
        if found and spec["command"] == "workbuddy":
            mjs = Path(found).parent / "resources" / "app.asar.unpacked" / \
                "cli" / "dist" / "codebuddy-lite-wb.mjs"
            node = shutil.which("node")
            if mjs.is_file() and node:
                argv = [node, str(mjs), "--version"]
            else:
                argv = None
        elif found and spec.get("probe_gui", True):
            argv = [found, "--version"]
        else:
            argv = None
        if found and argv:
            try:
                proc = subprocess.run(argv, capture_output=True, text=True,
                                      errors="replace", timeout=8)
                output = (proc.stdout or proc.stderr).strip().splitlines()
                row["version"] = clean(output[-1])[:80] if output else None
            except (OSError, subprocess.SubprocessError) as exc:
                row["version"] = None
                row["probe"] = "UNKNOWN/%s" % type(exc).__name__
        elif found:
            row["probe"] = "NOT_PROBED_GUI"
        rows.append(row)
    return rows


def _source_stats(root):
    files = [p for p in Path(root).rglob("*.py")
             if not any(part in {".venv", "venv", "__pycache__", "node_modules",
                                 ".git", "upstream", ".deps"} for part in p.relative_to(root).parts)]
    return {"files": len(files),
            "bytes": sum(p.stat().st_size for p in files),
            "lines": sum(len(p.read_text(encoding="utf-8", errors="replace").splitlines())
                         for p in files)}


def build_inventory(root, requirements=None, python_exe=None, installed=None,
                    venv_cfg=None, clients=None, runtime_version=None):
    root = Path(root)
    requirements = requirements or (root / "requirements.lock")
    scan = scan_source(root)
    declared = scan_requirements(requirements)
    local = local_modules(root)
    stdlib = set(sys.stdlib_module_names)

    external = []
    for module, data in sorted(scan["modules"].items()):
        if module in stdlib or module in LEGACY_STDLIB:
            continue
        if module in local:
            continue
        kind = "third_party" if module in IMPORT_TO_DIST else "unknown"
        external.append({"module": module, "kind": kind, **data})

    dist_names = [IMPORT_TO_DIST.get(item["module"], item["module"])
                  for item in external]
    dist_names += [declaration["name"] for declaration in declared.values()]
    dist_names = sorted(set(dist_names))
    if installed is None:
        probe = probe_python(python_exe, dist_names)
        installed = probe.get("installed", {})
    else:
        probe = {"status": "OK", "version": runtime_version, "base": None,
                 "installed": installed}

    dependencies, issues = [], []
    probe_ok = probe.get("status") == "OK"
    if not probe_ok:
        issues.append({"code": "INSTALLED_PROBE_UNKNOWN",
                       "detail": probe.get("reason") or "interpreter not answered"})
    for item in external:
        dist = IMPORT_TO_DIST.get(item["module"], item["module"])
        key = dist.lower().replace("_", "-")
        actual = installed.get(dist) or installed.get(key)
        if item["kind"] == "unknown" and actual is None:
            dependencies.append({
                "kind": "project_reference_unresolved", "module": item["module"],
                "distribution": None, "installed": None, "declared": None,
                "license": "N/A", "redistribution": "N/A", "files": item["files"],
                "examples": item["examples"],
                "note": "name referenced in code but has no local file or known distribution",
            })
            issues.append({"code": "UNRESOLVED_IMPORT",
                           "detail": "%s (%s)" % (item["module"],
                                                  item["examples"][0] if item["examples"] else "-")})
            continue
        declaration = declared.get(key)
        row = {"kind": "third_party", "module": item["module"],
               "distribution": dist, "installed": actual,
               "declared": declaration["version"] if declaration else None,
               "license": LICENSES.get(dist, "TO_CONFIRM"),
               "redistribution": "BUNDLE_WITH_LICENSE" if dist in LICENSES else "TO_CONFIRM",
               "files": item["files"], "examples": item["examples"]}
        if declaration is None:
            issues.append({"code": "UNDECLARED_IMPORT", "detail": dist})
        elif declaration["operator"] == "==" and actual and actual != declaration["version"]:
            issues.append({"code": "VERSION_CONFLICT",
                           "detail": "%s declared %s, installed %s"
                                     % (dist, declaration["version"], actual)})
            row["conflict"] = True
        if actual is None and probe_ok:
            issues.append({"code": "MISSING_DEPENDENCY", "detail": dist})
            row["missing"] = True
        dependencies.append(row)

    for key, declaration in sorted(declared.items()):
        if not any((row["distribution"] or "").lower().replace("_", "-") == key
                   for row in dependencies):
            dependencies.append({
                "kind": "third_party", "module": None, "distribution": declaration["name"],
                "installed": installed.get(declaration["name"]) or installed.get(key),
                "declared": declaration["version"],
                "license": LICENSES.get(declaration["name"], "TO_CONFIRM"),
                "redistribution": "BUNDLE_WITH_LICENSE",
                "files": 0, "examples": [], "declared_only": True,
                "note": "transitive or import name differs; keep the pin",
            })

    venv = inspect_venv(venv_cfg, probe.get("version"))
    for issue in venv.get("issues", []):
        issues.append({"code": issue, "detail": "venv base interpreter"})

    components = clients if clients is not None else _client_rows()
    for component in components:
        if component["found"] and component["redistribution"] == \
                "PROPRIETARY_NOT_REDISTRIBUTABLE":
            issues.append({"code": "NOT_REDISTRIBUTABLE", "detail": component["name"]})

    manifest = {
        "schema": "agenthub.dependency-inventory/1",
        "root_name": root.name,
        "source_baseline": {
            "requirements_sha256": _sha256(requirements),
            "venv_cfg_sha256": _sha256(venv_cfg),
            "source": _source_stats(root),
        },
        "runtime": {
            "python": probe.get("version"),
            "base": probe.get("base"),
            "status": probe.get("status"),
            "reason": probe.get("reason"),
        },
        "venv": venv,
        "python_imports": {
            "stdlib_count": len([m for m in scan["modules"] if m in stdlib]),
            "own_source": sorted(local),
            "third_party": external,
        },
        "dependencies": dependencies,
        "vendored_components": scan_vendored(root),
        "components": components,
        "issues": issues,
        "counts": {
            "own_python_files": _source_stats(root)["files"],
            "third_party_packages": len(dependencies),
            "user_installed_clients": len([c for c in components if c["found"]]),
            "not_redistributable": len([c for c in components
                                        if c["redistribution"] ==
                                        "PROPRIETARY_NOT_REDISTRIBUTABLE"]),
            "license_to_confirm": len([c for c in components
                                        if c["license"] == "TO_CONFIRM"]),
        },
        "policy": {"upload": False, "generated_from": "local files and local binaries only",
                   "deterministic": True, "timestamps": "omitted"},
    }
    return manifest


def render_markdown(manifest):
    lines = ["# 依赖与可分发组件清单", "",
             "源码根：`%s`；Python %s；清单确定性生成，无时间戳。"
             % (manifest["root_name"], manifest["runtime"].get("python") or "UNKNOWN"), "",
             "## Python 依赖", "",
             "| 包 | 声明 | 实际 | 许可 | 可再分发 | 导入模块 | 备注 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in manifest["dependencies"]:
        note = "仅传递依赖" if row.get("declared_only") else (
            "缺失" if row.get("missing") else ("版本冲突" if row.get("conflict") else ""))
        lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            row["distribution"], row.get("declared") or "-",
            row.get("installed") or "-", row["license"],
            row["redistribution"], row.get("module") or "-", note))
    lines += ["", "## 用户自行安装的客户端", "",
              "| 组件 | 发现 | 版本 | 许可 | 分发策略 | 官方入口 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for row in manifest["components"]:
        lines.append("| %s | %s | %s | %s | %s | %s |" % (
            row["name"], "是" if row["found"] else "否", row.get("version") or "-",
            row["license"], row["redistribution"], row["official_url"]))
    lines += ["", "## 解释器", "",
              "- 运行时 Python：`%s`" % (manifest["runtime"].get("python") or "UNKNOWN"),
              "- venv 一致：`%s`；问题：%s" % (
                  manifest["venv"].get("consistent"),
                  ", ".join(manifest["venv"].get("issues") or []) or "无"),
              "", "## 需要发布者确认", ""]
    if manifest["issues"]:
        for issue in manifest["issues"]:
            lines.append("- `%s` — %s" % (issue["code"], issue["detail"]))
    else:
        lines.append("- 无")
    lines.append("")
    return "\n".join(lines)
