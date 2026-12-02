# -*- coding: utf-8 -*-
"""Read-only detector for AgentHub Controller MCP bindings.

Scans project-scoped and explicitly supplied client configs, then classifies
each agenthub server entry as OK / LEGACY_GATEWAY / WRONG_ROOT / OLD_VERSION /
INCOMPATIBLE_VERSION / PYTHON_TOO_OLD.  It never writes to any scanned file;
the before/after SHA-256 pair proves that.

The retired agenthub-leader gateway is reported, not modified or deleted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h05_common import (  # noqa: E402
    DEFAULT_ROOT, SERVER_MAX_EXCLUSIVE, SERVER_MIN_VERSION, SERVER_NAME,
    version_lt,
)

DEFAULT_GLOBAL_CONFIGS = [
    Path.home() / ".codex" / "config.toml",
    Path.home() / ".gemini" / "settings.json",
]
DEFAULT_EXTRA_CONFIGS = [
    # Explicitly supplied with --extra-config when the user wants a broader
    # read-only scan. No developer-machine path is assumed by default.
]


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_config(path: Path):
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".toml":
        import tomllib
        return tomllib.loads(text)
    return json.loads(text)


def _servers(document: dict[str, Any]) -> dict[str, Any]:
    for key in ("mcp_servers", "mcpServers"):
        value = document.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return [str(value)]


def _version_tuple(text: str) -> tuple[int, int, int]:
    match = re.search(r"(\d+)\s*\.\s*(\d+)\s*\.\s*(\d+)", str(text))
    if not match:
        return (0, 0, 0)
    return tuple(int(item) for item in match.groups())  # type: ignore[return-value]


def _server_constants(script: Path) -> tuple[str, str]:
    """Read SERVER_NAME / SERVER_VERSION constants without importing."""
    candidates = [script]
    root = script.parent.parent.parent
    candidates.append(root / "personal" / "controller" / "mcp_server.py")
    for item in candidates:
        if not item.is_file():
            continue
        text = item.read_text(encoding="utf-8", errors="replace")
        info = re.search(r"SERVER_INFO\s*=\s*\{([^}]*)\}", text, re.S)
        if info:
            block = info.group(1)
            name = re.search(r'["\']name["\']\s*:\s*["\']([^"\']+)', block)
            version = re.search(r'["\']version["\']\s*:\s*["\']([^"\']+)', block)
            if name and version:
                return name.group(1), version.group(1)
        name = re.search(r'SERVER_NAME\s*=\s*["\']([^"\']+)', text)
        version = re.search(r'SERVER_VERSION\s*=\s*["\']([^"\']+)', text)
        if name and version:
            return name.group(1), version.group(1)
    return "", ""


def _distribution_root(script: Path) -> Path | None:
    for parent in [script.parent, *script.parents]:
        if (parent / "personal" / "controller" / "mcp_server.py").is_file():
            return parent
    return None


def _python_version(command: str) -> tuple[int, int, int]:
    match = re.search(r"Python(\d+)\d?\d*", command.replace("\\", "/"), re.I)
    if match:
        # Directory names such as Python312 / Python38.
        digits = match.group(1)
        if len(digits) >= 2:
            if digits.startswith("3") and len(digits) >= 2:
                return (3, int(digits[1:]), 0)
            return (int(digits[0]), int(digits[1:]), 0)
    return (0, 0, 0)


def classify(name: str, entry: dict[str, Any], config_path: Path,
             expected_root: Path) -> dict[str, Any]:
    command = str(entry.get("command") or entry.get("cmd") or "")
    args = _as_list(entry.get("args"))
    cwd = str(entry.get("cwd") or "")
    joined = " ".join([name, command, *args, cwd]).lower()
    findings: list[str] = []
    detail: dict[str, Any] = {
        "name": name, "config": str(config_path), "command": command,
        "args": args, "cwd": cwd,
    }
    script_text = next((item for item in args if item.lower().endswith(".py")), "")
    if not script_text:
        script_text = next((item for item in args if "server" in item.lower()), "")
    script = Path(script_text)
    if not script.is_absolute():
        script = (Path(cwd) if cwd else config_path.parent) / script
    try:
        script = script.resolve()
    except OSError:
        pass
    detail["resolved_script"] = str(script)

    if ("agenthub-leader" in name.lower() or "ah_mcp_live_poc" in joined
            or "gateway-mock" in joined):
        findings.append("LEGACY_GATEWAY")
    if not script.is_file():
        findings.append("CONFIG_INCOMPLETE")
    else:
        distribution = _distribution_root(script)
        detail["distribution_root"] = str(distribution) if distribution else None
        expected_script = (expected_root / "personal" / "controller" / "mcp_server.py").resolve()
        if script != expected_script:
            findings.append("WRONG_ROOT")
        if distribution:
            server_name, server_version = _server_constants(
                distribution / "personal" / "controller" / "mcp_server.py")
            detail["server_name"] = server_name
            detail["server_version"] = server_version
            if server_name and server_name != SERVER_NAME:
                if "gateway-mock" in server_name:
                    findings.append("LEGACY_GATEWAY")
                else:
                    findings.append("OLD_SERVER_NAME")
            parsed = _version_tuple(server_version)
            if parsed != (0, 0, 0) and version_lt(parsed, _version_tuple(SERVER_MIN_VERSION)):
                findings.append("OLD_VERSION")
            elif parsed != (0, 0, 0) and not version_lt(parsed, _version_tuple(SERVER_MAX_EXCLUSIVE)):
                findings.append("INCOMPATIBLE_VERSION")
    py_version = _python_version(command)
    if py_version != (0, 0, 0) and py_version < (3, 10, 0):
        findings.append("PYTHON_TOO_OLD")
    detail["python_version"] = ".".join(str(item) for item in py_version) if py_version != (0, 0, 0) else None
    findings = sorted(set(findings))
    detail["classification"] = "OK" if not findings else findings[0]
    detail["findings"] = findings
    detail["ok"] = not findings
    return detail


def scan(path: Path, expected_root: Path) -> dict[str, Any]:
    before = _sha256(path)
    result: dict[str, Any] = {"path": str(path), "exists": path.is_file(),
                              "sha256_before": before, "entries": [],
                              "error": None}
    if not path.is_file():
        result["sha256_after"] = None
        return result
    try:
        document = _read_config(path)
    except Exception as exc:  # noqa: BLE001
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        result["sha256_after"] = _sha256(path)
        return result
    servers = _servers(document if isinstance(document, dict) else {})
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            continue
        if "agenthub" not in str(name).lower() and "agenthub" not in json.dumps(entry).lower():
            continue
        result["entries"].append(classify(str(name), entry, path, expected_root))
    result["sha256_after"] = _sha256(path)
    result["unchanged"] = result["sha256_before"] == result["sha256_after"]
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=None,
                        help="project directory to scan (project-scoped configs)")
    parser.add_argument("--root", default=str(DEFAULT_ROOT),
                        help="expected Controller distribution root")
    parser.add_argument("--extra-config", action="append", default=[],
                        help="additional config file to scan (read-only)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    expected_root = Path(args.root).resolve()
    configs: list[Path] = []
    if args.project:
        project = Path(args.project).resolve()
        configs.extend([
            project / ".codex" / "config.toml",
            project / ".mcp.json",
            project / ".agents" / "mcp_config.json",
        ])
    configs.extend(DEFAULT_GLOBAL_CONFIGS)
    configs.extend(DEFAULT_EXTRA_CONFIGS)
    configs.extend(Path(item) for item in args.extra_config)

    seen = set()
    scanned = []
    for path in configs:
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        scanned.append(scan(path, expected_root))

    entries = [entry for item in scanned for entry in item.get("entries") or []]
    bad = [entry for entry in entries if not entry.get("ok")]
    modified = [item for item in scanned if item.get("exists") and not item.get("unchanged")]
    report = {
        "schema": "agenthub.h05.binding-detect/1",
        "expected_root": str(expected_root),
        "expected_server_name": SERVER_NAME,
        "compatible_versions": "[%s,%s)" % (SERVER_MIN_VERSION, SERVER_MAX_EXCLUSIVE),
        "scanned": scanned,
        "entries": entries,
        "summary": {
            "configs_scanned": len(scanned),
            "entries": len(entries),
            "ok": len(entries) - len(bad),
            "bad": len(bad),
            "legacy_gateway": sum("LEGACY_GATEWAY" in (e.get("findings") or []) for e in entries),
            "wrong_root": sum("WRONG_ROOT" in (e.get("findings") or []) for e in entries),
            "old_version": sum("OLD_VERSION" in (e.get("findings") or []) for e in entries),
            "incompatible_version": sum("INCOMPATIBLE_VERSION" in (e.get("findings") or []) for e in entries),
            "python_too_old": sum("PYTHON_TOO_OLD" in (e.get("findings") or []) for e in entries),
            "modified_configs": len(modified),
        },
        "status": "DETECT_OK" if not modified else "DETECT_VIOLATION",
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("STATUS", report["status"])
        for item in scanned:
            print(("FOUND " if item["exists"] else "MISS  ") + item["path"])
            for entry in item.get("entries") or []:
                print("  - %(name)s -> %(classification)s %(findings)s" % entry)
        print(json.dumps(report["summary"], ensure_ascii=False, sort_keys=True))
    return 0 if report["status"] == "DETECT_OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
