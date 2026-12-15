# -*- coding: utf-8 -*-
"""Executable discovery with explicit shim handling.

Rules enforced here:

* a ``.cmd``/``.ps1`` wrapper is only a *hint*; the real target is resolved and
  checked for existence before it can be selected;
* a broken shim is never selected, even if it is the first PATH entry;
* duplicates are compared by version, stability and mtime — never by PATH
  order alone, so an old installation that happens to sit earlier in PATH
  cannot win;
* probing runs ``--version`` only (never ``--help`` unless requested, never a
  prompt) under a minimal environment with no credential variables.

The module never reads a credential file.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .models import ExecutableCandidate
from .util import first_line, read_text, redact_path, sha256_file, version_tuple

_ENV_ALLOWLIST = ("PATH", "SystemRoot", "SystemDrive", "ComSpec", "WINDIR",
                  "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA",
                  "APPDATA", "ProgramFiles", "ProgramFiles(x86)",
                  "ProgramW6432", "NODE_PATH", "CODEX_HOME")
_FILE_SUFFIXES = (".exe", ".js", ".mjs", ".cjs", ".cmd", ".bat", ".ps1")
_MISSING = object()


def _minimal_env(extra: dict | None = None) -> dict:
    env = {key: os.environ[key] for key in _ENV_ALLOWLIST if os.environ.get(key)}
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    for key, value in (extra or {}).items():
        env[str(key)] = str(value)
    return env


def path_dirs() -> list[str]:
    raw = os.environ.get("PATH", "")
    dirs = [item for item in raw.split(os.pathsep) if item.strip()]
    extras = [
        str(Path(os.environ.get("APPDATA", "")) / "npm") if os.environ.get("APPDATA") else "",
        str(Path(os.environ.get("ProgramFiles", "")) / "nodejs") if os.environ.get("ProgramFiles") else "",
    ]
    for item in extras:
        if item and item not in dirs:
            dirs.append(item)
    return dirs


def command_extensions() -> list[str]:
    pathext = [item.lower() for item in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
               if item.strip()]
    ordered = [".exe", ".cmd", ".bat", ".ps1", ""]
    for item in pathext:
        if item not in ordered:
            ordered.append(item)
    return ordered


def enumerate_sources(command: str) -> list[tuple[Path, str]]:
    """Return every existing file that could answer to ``command``."""
    found = []
    seen = set()
    if os.path.isabs(command):
        path = Path(command)
        if path.is_file():
            return [(path, path.suffix.lower().lstrip(".") or "exe")]
        return []
    for index, directory in enumerate(path_dirs()):
        base = Path(directory)
        if not base.is_dir():
            continue
        for extension in command_extensions():
            candidate = base / (command + extension)
            try:
                if not candidate.is_file():
                    continue
                key = str(candidate).lower()
                if key in seen:
                    continue
                seen.add(key)
                found.append((candidate, extension.lstrip(".") or "exe"))
            except OSError:
                continue
    return found


def _expand(token: str, base: Path, variables: dict) -> str:
    text = str(token or "").strip().strip('"').strip("'")
    text = text.replace("${env:", "$env:")
    text = text.replace("${basedir}", str(base)).replace("$basedir", str(base))
    text = text.replace("${PSScriptRoot}", str(base)).replace("$PSScriptRoot", str(base))
    text = text.replace("%~dp0", str(base) + os.sep).replace("%dp0%", str(base) + os.sep)
    for pattern in (r"\$env:([A-Za-z_][A-Za-z0-9_]*)", r"%([A-Za-z_][A-Za-z0-9_]*)%"):
        def env_replace(match):
            return os.environ.get(match.group(1), "")
        text = re.sub(pattern, env_replace, text)
    for name in sorted(variables, key=len, reverse=True):
        text = text.replace("$" + name, str(variables[name]))
        text = text.replace("${" + name + "}", str(variables[name]))
    if os.name == "nt":
        text = text.replace("$exe", ".exe")
    text = text.replace("`", "")
    if text.startswith(".\\"):
        text = str(base) + text[1:]
    elif text.startswith("./"):
        text = str(base) + text[1:]
    elif text.startswith("/") and os.name == "nt":
        text = str(base) + text
    return text


def _variables(text: str) -> dict:
    variables = {}
    for match in re.finditer(r'^\s*\$([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"([^"]*)"', text,
                             re.MULTILINE):
        variables[match.group(1)] = match.group(2)
    for match in re.finditer(
            r'^\s*\$([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:Join-Path\s+)?\$env:([A-Za-z_]+)\s+"([^"]*)"',
            text, re.MULTILINE):
        variables[match.group(1)] = str(Path(os.environ.get(match.group(2), "")) / match.group(3))
    for match in re.finditer(r'^\s*set\s+"([A-Za-z_][A-Za-z0-9_]*)=([^"]*)"', text,
                             re.MULTILINE | re.IGNORECASE):
        variables[match.group(1)] = match.group(2)
    return variables


def _tokens(line: str) -> list[str]:
    quoted = re.findall(r'"([^"]+)"', line)
    if quoted:
        return quoted
    after = line.split("&", 1)[1] if "&" in line else line
    return re.findall(r"\$[A-Za-z_][A-Za-z0-9_:]*|%\~dp0[^\s\"']*", after)


def _looks_like_entry(token: str) -> bool:
    low = token.lower().strip()
    if low.endswith((".js", ".mjs", ".cjs", ".exe", ".cmd", ".bat", ".ps1")):
        return True
    return False


def _is_node_interpreter(token: str) -> bool:
    name = Path(token).name.lower()
    return name in {"node", "node.exe"}


def _find_package_root(entry: Path, max_depth: int = 5) -> Path | None:
    current = entry.parent
    for _ in range(max_depth):
        if (current / "package.json").is_file():
            return current
        current = current.parent
        if not current.is_dir():
            break
    return None


def _package_version(entry: Path) -> str:
    root = _find_package_root(entry)
    if not root:
        return ""
    try:
        import json
        document = json.loads((root / "package.json").read_text(encoding="utf-8-sig"))
        return _normalize_version(str(document.get("version") or ""))
    except (OSError, ValueError):
        return ""


def _normalize_version(value: str) -> str:
    match = re.search(r"\d+\.\d+\.\d+", str(value or ""))
    return match.group(0) if match else str(value or "")


def _follow_native(entry: Path) -> Path | None:
    """Follow the JS launcher to the native binary when the layout is known."""
    path_text = str(entry).lower()
    if "/node_modules/@openai/codex/" in path_text.replace("\\", "/") \
            or "\\node_modules\\@openai\\codex\\" in path_text.lower():
        root = _find_package_root(entry)
        if root:
            patterns = [
                str(root / "node_modules" / "@openai" / "codex-win32-x64" / "vendor"
                    / "*" / "bin" / "codex.exe"),
                str(root / "node_modules" / "@openai" / "codex-*" / "vendor"
                    / "*" / "bin" / "codex.exe"),
            ]
            for pattern in patterns:
                matches = sorted(glob.glob(pattern), key=lambda item: os.path.getmtime(item)
                                 if os.path.exists(item) else 0, reverse=True)
                for match in matches:
                    if os.path.isfile(match):
                        return Path(match)
    sibling = entry.parent / (entry.stem + ".exe")
    if sibling.is_file():
        return sibling
    return None


def parse_shim(path: Path, _depth: int = 0) -> dict:
    """Resolve a wrapper to its real entry.  Returns a typed document."""
    path = Path(path)
    try:
        text = read_text(path, limit=131072)
    except OSError as exc:
        return {"broken": True, "reason": "SHIM_UNREADABLE",
                "detail": "%s: %s" % (type(exc).__name__, exc)}
    base = path.parent
    variables = _variables(text)
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.lower().startswith("rem "):
            continue
        if "test-path" in line.lower() and "&" not in line:
            continue
        if line.startswith("if ") and "&" not in line:
            continue
        lines.append(line)
    entry_token = ""
    interpreter_token = ""
    for line in lines:
        if "&" not in line and not line.startswith(('"', "'")):
            continue
        tokens = []
        for token in _tokens(line):
            expanded = _expand(token, base, variables)
            if expanded and _looks_like_entry(expanded):
                tokens.append(expanded)
        if not tokens:
            continue
        scripts = [item for item in tokens if item.lower().endswith((".js", ".mjs", ".cjs"))]
        exes = [item for item in tokens if item.lower().endswith((".exe", ".cmd", ".bat", ".ps1"))]
        if scripts:
            entry_token = scripts[-1]
            node = next((item for item in exes if _is_node_interpreter(item)), "")
            interpreter_token = node or shutil.which("node") or ""
            break
        if exes:
            entry_token = exes[-1]
            break
    if not entry_token:
        return {"broken": True, "reason": "SHIM_NO_INVOCATION",
                "detail": "no executable or script target found in wrapper"}
    entry = Path(entry_token)
    if not entry.is_absolute():
        entry = base / entry
    if not entry.exists():
        return {"broken": True, "reason": "SHIM_TARGET_MISSING",
                "target": str(entry),
                "detail": "wrapper points to a missing target"}
    if entry.suffix.lower() in {".cmd", ".bat", ".ps1"} and _depth < 2:
        nested = parse_shim(entry, _depth + 1)
        if nested.get("entry_path"):
            return nested
        return nested
    native = _follow_native(entry) if entry.suffix.lower() in {".js", ".mjs", ".cjs"} else None
    entry_kind = "exe"
    if native:
        entry = native
    elif entry.suffix.lower() in {".js", ".mjs", ".cjs"}:
        entry_kind = "script"
    interpreter = interpreter_token
    if entry_kind == "script" and not interpreter:
        interpreter = shutil.which("node") or ""
    return {
        "entry_path": str(entry),
        "entry_kind": entry_kind,
        "interpreter_path": interpreter if entry_kind == "script" else "",
        "package_root": str(_find_package_root(entry) or ""),
        "package_version": _package_version(entry),
        "broken": False,
        "reason": "",
        "target": str(entry),
    }


def candidate_from_source(command: str, source: Path, source_kind: str,
                          path_index: int) -> ExecutableCandidate:
    candidate = ExecutableCandidate(
        command=command, source_path=str(source), source_kind=source_kind,
        path_index=path_index,
    )
    suffix = source.suffix.lower()
    if os.name == "nt" and not suffix:
        try:
            head = read_text(source, limit=32)
        except OSError:
            head = ""
        if head.startswith("#!"):
            candidate.broken = True
            candidate.broken_reason = "POSIX_SHIM_NOT_WINDOWS_EXECUTABLE"
            candidate.entry_path = str(source)
            return candidate
    if suffix in {".cmd", ".bat", ".ps1"}:
        parsed = parse_shim(source)
        if parsed.get("broken"):
            candidate.broken = True
            candidate.broken_reason = str(parsed.get("reason") or "SHIM_UNRESOLVED")
            target = parsed.get("target")
            candidate.entry_path = str(target or "")
            return candidate
        candidate.entry_path = str(parsed.get("entry_path") or "")
        candidate.entry_kind = str(parsed.get("entry_kind") or "exe")
        candidate.interpreter_path = str(parsed.get("interpreter_path") or "")
        candidate.package_root = str(parsed.get("package_root") or "")
        candidate.package_version = str(parsed.get("package_version") or "")
    else:
        candidate.entry_path = str(source)
        candidate.entry_kind = "script" if suffix in {".js", ".mjs", ".cjs"} else "exe"
        candidate.package_root = str(_find_package_root(source) or "")
        candidate.package_version = _package_version(source)
    entry = Path(candidate.entry_path) if candidate.entry_path else None
    candidate.exists = bool(entry and entry.is_file())
    if not candidate.exists and not candidate.broken:
        candidate.broken = True
        candidate.broken_reason = "SHIM_TARGET_MISSING"
    if candidate.exists:
        try:
            candidate.sha256 = sha256_file(entry)
            candidate.mtime = entry.stat().st_mtime
        except OSError:
            candidate.broken = True
            candidate.broken_reason = "TARGET_UNREADABLE"
    if candidate.entry_kind == "script" and not candidate.interpreter_path:
        candidate.broken = True
        candidate.broken_reason = "SHIM_INTERPRETER_MISSING"
    return candidate


def probe_version(candidate: ExecutableCandidate, *, timeout: float = 20.0) -> dict:
    """Run ``--version`` only.  Never a prompt, never a credential variable."""
    if not candidate or not candidate.entry_path or candidate.broken:
        return {"ok": False, "reason": "NO_VALID_ENTRY", "version": ""}
    argv = [candidate.entry_path]
    if candidate.entry_kind == "script":
        if not candidate.interpreter_path:
            return {"ok": False, "reason": "NO_INTERPRETER", "version": ""}
        argv = [candidate.interpreter_path, candidate.entry_path]
    argv = argv + ["--version"]
    try:
        completed = subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True,
            env=_minimal_env(), timeout=float(timeout), check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "reason": "PROBE_FAILED",
                "detail": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                "version": ""}
    stdout = (completed.stdout or b"").decode("utf-8", "replace")
    stderr = (completed.stderr or b"").decode("utf-8", "replace")
    text = first_line(stdout) or first_line(stderr)
    version = ""
    match = re.search(r"(?<![A-Za-z0-9])(\d+\.\d+\.\d+(?:[-.+][A-Za-z0-9._-]+)?)", text)
    if match:
        version = match.group(1)
    ok = completed.returncode == 0 and bool(text)
    return {
        "ok": ok,
        "exit_code": int(completed.returncode),
        "stdout_preview": stdout.strip()[:240],
        "stderr_preview": stderr.strip()[:200],
        "line": text,
        "version": version,
    }


def _dedupe(candidates: list[ExecutableCandidate]) -> list[ExecutableCandidate]:
    best = {}
    for item in candidates:
        key = item.identity
        existing = best.get(key)
        if existing is None or item.sort_key() > existing.sort_key():
            best[key] = item
    return list(best.values())


def _duplicate_document(candidates: list[ExecutableCandidate]) -> list[dict]:
    """Report distinct *installations*, not the cmd/ps1 shims of one install."""
    valid = [item for item in candidates if item.exists and not item.broken]
    unique = {}
    for item in valid:
        unique.setdefault(item.identity, item)
    if len(unique) < 2:
        return []
    items = sorted(unique.values(), key=lambda item: item.sort_key(), reverse=True)
    versions = sorted({item.version or item.package_version for item in items if
                       (item.version or item.package_version)})
    roots = sorted({redact_path(item.package_root) for item in items if item.package_root})
    return [{
        "command": items[0].command,
        "package_roots": roots,
        "versions": versions,
        "sources": [item.to_dict() for item in items],
        "status": "DIFFERENT_VERSIONS" if len(versions) > 1 else "SAME_VERSION",
    }]


def discover_command(command: str, *, probe: bool = False, timeout: float = 20.0) -> dict:
    sources = enumerate_sources(command)
    candidates = [candidate_from_source(command, path, kind, index)
                  for index, (path, kind) in enumerate(sources)]
    valid = [item for item in candidates if item.exists and not item.broken]
    unique = _dedupe(valid)
    unique.sort(key=lambda item: item.sort_key(), reverse=True)
    selected = unique[0] if unique else None
    reason = ""
    if selected:
        reason = "ONLY_CANDIDATE" if len(unique) == 1 else "HIGHEST_VERSION_AND_STABILITY"
        if probe:
            result = probe_version(selected, timeout=timeout)
            selected.probe_attempted = True
            selected.probe_ok = bool(result.get("ok"))
            if result.get("version"):
                selected.version = result["version"]
                selected.version_source = "probe"
            elif selected.package_version:
                selected.version = selected.package_version
                selected.version_source = "package"
        elif selected.package_version:
            selected.version = selected.package_version
            selected.version_source = "package"
    duplicates = _duplicate_document(candidates)
    windows_broken = [item for item in candidates if item.broken and
                      item.broken_reason != "POSIX_SHIM_NOT_WINDOWS_EXECUTABLE"]
    if candidates and not valid:
        shim_status = "BROKEN"
    elif windows_broken:
        shim_status = "PARTIAL"
    elif candidates:
        shim_status = "OK"
    else:
        shim_status = "NOT_FOUND"
    return {
        "command": command,
        "sources": [item.to_dict() for item in candidates],
        "candidates": [item.to_dict() for item in unique],
        "selected": selected,
        "selection_reason": reason if selected else "NO_USABLE_CANDIDATE",
        "duplicates": duplicates,
        "shim_status": shim_status,
        "broken_sources": [item.to_dict() for item in candidates if item.broken],
        "model_requests": 0,
    }


def probe_help(candidate: ExecutableCandidate, *, timeout: float = 20.0) -> dict:
    """Optional ``--help`` capture for capability-declaration checks."""
    if not candidate or candidate.broken:
        return {"ok": False, "reason": "NO_VALID_ENTRY", "text": ""}
    argv = [candidate.entry_path]
    if candidate.entry_kind == "script":
        argv = [candidate.interpreter_path, candidate.entry_path]
    argv = argv + ["--help"]
    try:
        completed = subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True,
            env=_minimal_env(), timeout=float(timeout), check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "reason": "HELP_PROBE_FAILED", "text": "",
                "detail": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
    stdout = (completed.stdout or b"").decode("utf-8", "replace")
    stderr = (completed.stderr or b"").decode("utf-8", "replace")
    return {
        "ok": completed.returncode == 0,
        "exit_code": int(completed.returncode),
        "text": (stdout or stderr)[:200000],
        "model_requests": 0,
        "version_tuple": version_tuple(candidate.version),
    }
