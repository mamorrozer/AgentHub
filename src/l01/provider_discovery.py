"""Read-only, zero-credential, zero-model-request provider discovery & verification.

This module inspects local Gemini/Antigravity (``agy.exe``) and Codex (``codex``)
executables, verifies SHA-256 pins and versions before probing, and records
read-only CLI discovery facts without reading user credential files or making
any model completion requests (``model_requests=0``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "agenthub.l01.provider-discovery/1"
ROOT = Path(__file__).resolve().parents[2]

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SEMVER_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?)\b")
_MODEL_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{1,127}$")
_ENV_ALLOWLIST = (
    "SystemRoot",
    "SystemDrive",
    "ComSpec",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "PATH",
    "PATHEXT",
    "CODEX_HOME",
    "HOME",
    "NODE_PATH",
)


def _minimal_env() -> dict[str, str]:
    return {k: os.environ[k] for k in _ENV_ALLOWLIST if os.environ.get(k)}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _run_readonly(argv: list[str], *, timeout: float = 12.0) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            argv,
            cwd=str(ROOT),
            env=_minimal_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(timeout),
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return {
            "executed": True,
            "exit_code": int(completed.returncode),
            "stdout": (completed.stdout or "").strip(),
            "stderr": (completed.stderr or "").strip(),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "executed": False,
            "exit_code": None,
            "stdout": "",
            "stderr": f"{type(exc).__name__}: {str(exc)[:200]}",
        }


def _authenticode_status(path: Path) -> dict[str, Any]:
    if os.name != "nt":
        return {"checked": False, "status": "UNCHECKED_NON_WINDOWS", "signer": None}
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        return {"checked": False, "status": "UNCHECKED_NO_POWERSHELL", "signer": None}
    script = (
        f"$s = Get-AuthenticodeSignature -LiteralPath '{str(path).replace(chr(39), chr(39)*2)}'; "
        "[PSCustomObject]@{Status=[string]$s.Status; Signer=($s.SignerCertificate.Subject)} | ConvertTo-Json -Compress"
    )
    res = _run_readonly([shell, "-NoProfile", "-NonInteractive", "-Command", script], timeout=10.0)
    if not res["executed"] or res["exit_code"] != 0 or not res["stdout"]:
        return {"checked": False, "status": "UNCHECKED", "signer": None}
    try:
        parsed = json.loads(res["stdout"])
        return {
            "checked": True,
            "status": str(parsed.get("Status") or "Unknown"),
            "signer": parsed.get("Signer"),
        }
    except ValueError:
        return {"checked": False, "status": "UNCHECKED", "signer": None}


def verify_executable(
    executable: str | Path | None,
    *,
    expected_sha256: str | None = None,
    require_pin: bool = False,
    check_authenticode: bool = False,
) -> dict[str, Any]:
    """Verify executable existence, SHA-256 pin, and optional Authenticode signature."""
    if not executable:
        return {
            "ok": False,
            "code": "EXECUTABLE_NOT_FOUND",
            "detail": "executable path is empty",
            "executable": None,
            "sha256": None,
            "bytes": None,
            "pin_ok": False,
        }
    path = Path(str(executable))
    try:
        resolved = path.resolve()
    except OSError as exc:
        return {
            "ok": False,
            "code": "EXECUTABLE_NOT_FOUND",
            "detail": str(exc),
            "executable": str(path),
            "sha256": None,
            "bytes": None,
            "pin_ok": False,
        }
    if not resolved.is_file():
        return {
            "ok": False,
            "code": "EXECUTABLE_NOT_FOUND",
            "detail": f"executable does not exist: {resolved}",
            "executable": str(resolved),
            "sha256": None,
            "bytes": None,
            "pin_ok": False,
        }

    actual_sha = _sha256_file(resolved)
    size_bytes = resolved.stat().st_size
    pin = str(expected_sha256 or "").strip().lower()
    if require_pin and not pin:
        return {
            "ok": False,
            "code": "BINARY_PIN_REQUIRED",
            "detail": "executable SHA-256 pin is required",
            "executable": str(resolved),
            "sha256": actual_sha,
            "bytes": size_bytes,
            "pin_ok": False,
        }
    if pin:
        if not _HEX64_RE.fullmatch(pin) or pin != actual_sha:
            return {
                "ok": False,
                "code": "BINARY_PIN_MISMATCH",
                "detail": f"executable SHA-256 {actual_sha} does not match expected pin {pin}",
                "executable": str(resolved),
                "sha256": actual_sha,
                "expected_sha256": pin,
                "bytes": size_bytes,
                "pin_ok": False,
            }

    auth_sig = _authenticode_status(resolved) if check_authenticode else {
        "checked": False,
        "status": "SKIPPED",
        "signer": None,
    }
    return {
        "ok": True,
        "code": "OK",
        "detail": "executable verified",
        "executable": str(resolved),
        "sha256": actual_sha,
        "expected_sha256": pin or None,
        "bytes": size_bytes,
        "pin_ok": bool(pin),
        "authenticode": auth_sig,
    }


def _locate_agy(explicit: str | Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(str(explicit)))
    env_override = os.environ.get("AGENTHUB_AGY_EXE", "").strip()
    if env_override:
        candidates.append(Path(env_override))
    candidates.append(ROOT / "tools" / "agy" / "bin" / "agy.exe")
    # Support worktree layouts where tools/agy lives at the parent workspace root
    if len(ROOT.parents) >= 2:
        candidates.append(ROOT.parents[1] / "tools" / "agy" / "bin" / "agy.exe")
    try:
        from antigravity_worker.discovery import locate_agy_cli

        located = locate_agy_cli()
        if located is not None:
            candidates.append(located)
    except Exception:  # noqa: BLE001
        pass
    on_path = shutil.which("agy")
    if on_path:
        candidates.append(Path(on_path))
    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def _locate_codex(explicit: str | Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(str(explicit)))
    env_override = os.environ.get("CODEX_EXE", "").strip()
    if env_override:
        candidates.append(Path(env_override))
    on_path = shutil.which("codex")
    if on_path:
        candidates.append(Path(on_path))
    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def parse_agy_models_output(stdout_text: str) -> list[dict[str, str]]:
    """Parse ``agy models`` tab-separated output, ignoring status banners."""
    models: list[dict[str, str]] = []
    for raw_line in (stdout_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching "):
            continue
        parts = line.split("\t", 1)
        slug = parts[0].strip()
        if not _MODEL_SLUG_RE.fullmatch(slug):
            continue
        display = parts[1].strip() if len(parts) > 1 else slug
        family = "claude" if slug.startswith("claude") else ("gemini" if slug.startswith("gemini") else "other")
        models.append({"model_id": slug, "display_name": display, "family": family})
    return models


def _parse_version(text: str) -> str | None:
    match = _SEMVER_RE.search(text or "")
    return match.group(1) if match else None


def _parse_codex_auth(exit_code: int | None, text: str) -> dict[str, Any]:
    try:
        from agenthub_ext.discovery import parse_codex_auth_status

        return parse_codex_auth_status(exit_code if exit_code is not None else 1, text)
    except Exception:  # noqa: BLE001
        lowered = (text or "").lower()
        if exit_code == 0 and "logged in" in lowered:
            method = "chatgpt_oauth" if "chatgpt" in lowered else ("api_key" if "api key" in lowered else "unknown")
            return {
                "auth_status": "LOGGED_IN",
                "auth_method": method,
                "subscription_status": "UNKNOWN",
            }
        return {
            "auth_status": "NOT_LOGGED_IN" if exit_code not in (None, 0) else "UNKNOWN",
            "auth_method": "unknown",
            "subscription_status": "UNKNOWN",
        }


def discover_antigravity_cli(
    *,
    executable: str | Path | None = None,
    expected_sha256: str | None = None,
    expected_version: str | None = None,
    require_pin: bool = False,
    run_probes: bool = True,
    check_authenticode: bool = False,
) -> dict[str, Any]:
    """Discover and verify the standalone Antigravity CLI without model requests."""
    located = _locate_agy(executable)
    exe_check = verify_executable(
        located,
        expected_sha256=expected_sha256,
        require_pin=require_pin,
        check_authenticode=check_authenticode and located is not None,
    )
    result: dict[str, Any] = {
        "provider": "antigravity",
        "client_id": "antigravity-cli",
        "ok": exe_check["ok"],
        "code": exe_check["code"],
        "detail": exe_check["detail"],
        "executable": exe_check["executable"],
        "executable_sha256": exe_check["sha256"],
        "expected_sha256": exe_check.get("expected_sha256"),
        "pin_ok": exe_check["pin_ok"],
        "authenticode": exe_check.get("authenticode"),
        "version": None,
        "expected_version": expected_version,
        "version_ok": expected_version is None,
        "discovered_models": [],
        "model_requests": 0,
        "execution_verified": False,
        "availability": "BLOCKED" if not exe_check["ok"] else "DISCOVERED_UNVERIFIED",
        "probed_at": datetime.now(timezone.utc).isoformat(),
    }
    if not exe_check["ok"] or not run_probes or not exe_check["executable"]:
        return result

    exe = exe_check["executable"]
    ver_probe = _run_readonly([exe, "--version"], timeout=12.0)
    version = _parse_version(ver_probe["stdout"] or ver_probe["stderr"]) if ver_probe["exit_code"] == 0 else None
    result["version"] = version
    if expected_version and version != expected_version:
        result["ok"] = False
        result["code"] = "VERSION_MISMATCH"
        result["detail"] = f"expected version {expected_version!r}, got {version!r}"
        result["version_ok"] = False
        result["availability"] = "BLOCKED"
        return result
    if ver_probe["exit_code"] != 0:
        result["ok"] = False
        result["code"] = "VERSION_PROBE_FAILED"
        result["detail"] = ver_probe["stderr"] or "agy --version failed"
        result["availability"] = "BLOCKED"
        return result

    result["version_ok"] = True
    models_probe = _run_readonly([exe, "models"], timeout=20.0)
    if models_probe["exit_code"] == 0:
        result["discovered_models"] = parse_agy_models_output(models_probe["stdout"])
    else:
        result["models_probe_error"] = models_probe["stderr"] or f"exit={models_probe['exit_code']}"
    return result


def discover_codex_cli(
    *,
    executable: str | Path | None = None,
    expected_sha256: str | None = None,
    expected_version: str | None = None,
    require_pin: bool = False,
    run_probes: bool = True,
) -> dict[str, Any]:
    """Discover and verify the Codex CLI without reading user credentials or calling models."""
    located = _locate_codex(executable)
    exe_check = verify_executable(
        located,
        expected_sha256=expected_sha256,
        require_pin=require_pin,
        check_authenticode=False,
    )
    result: dict[str, Any] = {
        "provider": "codex",
        "client_id": "codex",
        "ok": exe_check["ok"],
        "code": exe_check["code"],
        "detail": exe_check["detail"],
        "executable": exe_check["executable"],
        "executable_sha256": exe_check["sha256"],
        "expected_sha256": exe_check.get("expected_sha256"),
        "pin_ok": exe_check["pin_ok"],
        "version": None,
        "expected_version": expected_version,
        "version_ok": expected_version is None,
        "auth": {"auth_status": "UNVERIFIED", "auth_method": "unknown", "subscription_status": "UNKNOWN"},
        "login_proves_model_availability": False,
        "discovered_models": [],
        "model_requests": 0,
        "execution_verified": False,
        "availability": "BLOCKED" if not exe_check["ok"] else "DISCOVERED_UNVERIFIED",
        "probed_at": datetime.now(timezone.utc).isoformat(),
    }
    if not exe_check["ok"] or not run_probes or not exe_check["executable"]:
        return result

    exe = exe_check["executable"]
    ver_probe = _run_readonly([exe, "--version"], timeout=12.0)
    version = _parse_version(ver_probe["stdout"] or ver_probe["stderr"]) if ver_probe["exit_code"] == 0 else None
    result["version"] = version
    # pin-sync historically stored the complete "codex-cli X.Y.Z" line.
    pinned = expected_version.removeprefix("codex-cli ") if isinstance(expected_version, str) else expected_version
    if expected_version and version != pinned:
        result["ok"] = False
        result["code"] = "VERSION_MISMATCH"
        result["detail"] = f"expected version {expected_version!r}, got {version!r}"
        result["version_ok"] = False
        result["availability"] = "BLOCKED"
        return result
    if ver_probe["exit_code"] != 0:
        result["ok"] = False
        result["code"] = "VERSION_PROBE_FAILED"
        result["detail"] = ver_probe["stderr"] or "codex --version failed"
        result["availability"] = "BLOCKED"
        return result

    result["version_ok"] = True
    login_probe = _run_readonly([exe, "login", "status"], timeout=12.0)
    combined = "\n".join(p for p in (login_probe["stdout"], login_probe["stderr"]) if p)
    auth_info = _parse_codex_auth(login_probe["exit_code"], combined)
    # Login status never establishes subscription or model availability.
    auth_info["subscription_status"] = "UNKNOWN"
    result["auth"] = auth_info
    return result


def discover_all(
    *,
    run_probes: bool = True,
    check_authenticode: bool = False,
) -> dict[str, Any]:
    """Return a combined read-only discovery report for Gemini/Antigravity and Codex."""
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_requests": 0,
        "providers": {
            "antigravity": discover_antigravity_cli(
                run_probes=run_probes,
                check_authenticode=check_authenticode,
            ),
            "codex": discover_codex_cli(run_probes=run_probes),
        },
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Read-only L01 provider discovery (0 model requests)")
    parser.add_argument("--provider", choices=("all", "antigravity", "codex"), default="all")
    parser.add_argument("--no-probes", action="store_true")
    parser.add_argument("--authenticode", action="store_true")
    parser.add_argument("--out")
    args = parser.parse_args(argv)

    run_probes = not args.no_probes
    if args.provider == "antigravity":
        report: dict[str, Any] = discover_antigravity_cli(
            run_probes=run_probes,
            check_authenticode=args.authenticode,
        )
    elif args.provider == "codex":
        report = discover_codex_cli(run_probes=run_probes)
    else:
        report = discover_all(run_probes=run_probes, check_authenticode=args.authenticode)

    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
