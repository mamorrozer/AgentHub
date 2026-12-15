"""Owner-approved, no-model runtime discovery for one real worker binary.

`--version` is a process launch, so it still requires an explicit approval
record.  It never sends a prompt, never reads a credential file, and writes
only hashed probe evidence.  Authorization may use this probe for runtime
presence, but `execution_verified` remains false until a real model run is
verified by `l01.acceptance_verify`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence" / "runtime"
ALLOWED = {"deepseek", "codex", "doubao", "antigravity", "workbuddy-cn"}
_SEMVER_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?)\b")
_ENV_ALLOWLIST = ("SystemRoot", "SystemDrive", "ComSpec", "USERPROFILE", "APPDATA",
                  "LOCALAPPDATA", "TEMP", "TMP", "PATH", "CODEX_HOME", "HOME")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _minimal_env() -> dict:
    return {key: os.environ[key] for key in _ENV_ALLOWLIST if os.environ.get(key)}


def probe(client: str, executable: str, *, approved_by: str, timeout: float = 15.0,
          extra_argv: list[str] | None = None, expected_sha256: str | None = None) -> dict:
    key = str(client or "").strip().lower()
    if key not in ALLOWED:
        return {"ok": False, "code": "CLIENT_NOT_PROBED", "client": key,
                "allowed": sorted(ALLOWED)}
    exe = Path(str(executable or "")).resolve()
    if not exe.is_file():
        return {"ok": False, "code": "EXECUTABLE_NOT_FOUND", "client": key,
                "executable": str(exe)}
    if not str(approved_by or "").strip():
        return {"ok": False, "code": "OWNER_APPROVAL_REQUIRED", "client": key}
    exe_sha = _sha_file(exe)
    pin = str(expected_sha256 or "").strip().lower()
    if pin and exe_sha.lower() != pin:
        return {"ok": False, "code": "BINARY_PIN_MISMATCH", "client": key,
                "executable": str(exe), "executable_sha256": exe_sha,
                "expected_sha256": pin}
    argv = [str(exe), *(extra_argv or []), "--version"]
    try:
        completed = subprocess.run(
            argv, cwd=str(ROOT), env=_minimal_env(), stdin=subprocess.DEVNULL,
            capture_output=True, timeout=float(timeout), check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "code": "PROBE_FAILED", "client": key,
                "detail": "%s: %s" % (type(exc).__name__, str(exc)[:200])}
    stdout = completed.stdout or b""
    stderr = completed.stderr or b""
    text = (stdout or stderr).decode("utf-8", errors="replace").strip()
    ver_match = _SEMVER_RE.search(text)
    document = {
        "schema": "agenthub.l01.runtime-probe/1",
        "client": key,
        "executable": str(exe),
        "executable_sha256": exe_sha,
        "version_parsed": ver_match.group(1) if ver_match else None,
        "argv": argv,
        "exit_code": int(completed.returncode),
        "stdout_sha256": _sha(stdout),
        "stdout_preview": text[:400],
        "stderr_preview": stderr.decode("utf-8", errors="replace")[:200],
        "ok": completed.returncode == 0 and bool(text),
        "model_requests": 0,
        "model_request": False,
        "approval": {
            "approved_by": str(approved_by).strip(),
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "scope": "DISCOVERY_ONLY",
        },
    }
    return document


def _evidence_dir() -> Path:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        import agenthub_data_root
        resolved = agenthub_data_root.resolve("runtime_probe")
        if resolved is not None:
            return Path(resolved) / "evidence" / "runtime"
    except Exception:
        pass
    return EVIDENCE


def evidence_path(client: str, *, for_write: bool = False) -> Path:
    name = "%s.json" % client
    primary = _evidence_dir() / name
    if for_write:
        return primary
    if primary.is_file():
        return primary
    legacy = EVIDENCE / name
    if legacy.is_file():
        return legacy
    return primary


def record(document: dict, out: Path | None = None) -> Path:
    path = Path(out) if out else evidence_path(document["client"], for_write=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(str(tmp), str(path))
    return path


def load(client: str) -> dict:
    try:
        return json.loads(evidence_path(client, for_write=False).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def valid(client: str, executable: str | None = None, *, expected_sha256: str | None = None) -> bool:
    doc = load(client)
    if doc.get("schema") != "agenthub.l01.runtime-probe/1" or doc.get("client") != client:
        return False
    if doc.get("ok") is not True or int(doc.get("model_requests") or 0) != 0:
        return False
    if not str(doc.get("stdout_sha256") or ""):
        return False
    if expected_sha256:
        if str(doc.get("executable_sha256") or "").lower() != str(expected_sha256).strip().lower():
            return False
    if executable is not None:
        try:
            if doc.get("executable_sha256") != _sha_file(Path(executable)):
                return False
        except OSError:
            return False
    return True


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="No-model runtime discovery probe")
    parser.add_argument("--client", required=True)
    parser.add_argument("--executable", required=True)
    parser.add_argument("--approved-by", required=True)
    parser.add_argument("--approve", action="store_true",
                        help="explicit owner approval for this process launch")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if not args.approve:
        sys.stderr.write("OWNER_APPROVAL_REQUIRED: pass --approve after reviewing the plan\n")
        return 2
    doc = probe(args.client, args.executable, approved_by=args.approved_by)
    if not doc.get("ok"):
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return 1
    path = record(doc, Path(args.out) if args.out else None)
    print(json.dumps({"ok": True, "path": str(path), "model_requests": 0}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
