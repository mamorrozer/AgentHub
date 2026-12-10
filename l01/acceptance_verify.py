"""Verify one real L01 worker result and freeze the execution evidence.

This reads a result produced by the production bridge; it never launches a
worker.  It requires exactly one reported quota reservation, a RESULT_READY
status, `real_model_request=true`, and artifact hashes that re-check on disk.
Only then may `l01.capabilities` mark that client `execution_verified`.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence" / "acceptance"
CLIENTS = ("deepseek", "codex", "doubao", "workbuddy", "opencode", "antigravity")


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read(path: Path) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def verify(client: str, project: str, result_path: str, *, owner: str) -> dict:
    key = str(client or "").strip().lower()
    try:
        from . import registry
        key = registry.canonical(key)
    except Exception:  # noqa: BLE001 - unknown aliases stay closed
        pass
    if key not in CLIENTS:
        return {"ok": False, "code": "UNKNOWN_CLIENT", "client": key}
    if not str(owner or "").strip():
        return {"ok": False, "code": "OWNER_REQUIRED"}
    project_dir = Path(project).resolve()
    result_file = Path(result_path)
    if not result_file.is_file():
        return {"ok": False, "code": "RESULT_NOT_FOUND", "path": str(result_file)}
    result = _read(result_file)
    result_client = str(result.get("client_id") or "").strip().lower()
    try:
        from . import registry
        result_client = registry.canonical(result_client)
    except Exception:  # noqa: BLE001
        pass
    checks = {
        "schema": result.get("schema") == "agenthub.worker-result/1",
        "client": result_client == key,
        "result_ready": result.get("status") == "RESULT_READY",
        "real_model_request": result.get("real_model_request") is True,
        "artifact_hashes": bool(result.get("artifacts")),
        "quota_reservation": bool(result.get("quota_reservation_id")),
    }
    artifacts = []
    for item in result.get("artifacts") or []:
        relative = str((item or {}).get("path") or "")
        target = project_dir / relative
        expected = str((item or {}).get("sha256") or "")
        actual = _sha(target) if target.is_file() and relative else ""
        artifacts.append({"path": relative, "expected_sha256": expected,
                          "actual_sha256": actual,
                          "verified": bool(actual and actual == expected)})
    checks["artifact_hashes_match"] = bool(artifacts) and all(a["verified"] for a in artifacts)
    if not all(checks.values()):
        return {"ok": False, "code": "ACCEPTANCE_EVIDENCE_INCOMPLETE",
                "checks": checks, "artifacts": artifacts}

    # Quota evidence is read from the project state, not asserted from the result.
    try:
        from personal import quota
        snapshot = quota.snapshot(project_dir)
    except Exception as exc:  # noqa: BLE001 - evidence stays closed
        return {"ok": False, "code": "QUOTA_EVIDENCE_UNAVAILABLE",
                "detail": str(exc)[:200], "checks": checks}
    committed = [r for r in snapshot.get("reservations") or []
                 if r.get("reservation_id") == result.get("quota_reservation_id")
                 and r.get("state") == "COMMITTED"]
    reported = [u for u in snapshot.get("usage") or []
                if u.get("reservation_id") == result.get("quota_reservation_id")
                and u.get("usage_status") == "REPORTED"]
    if len(committed) != 1 or len(reported) != 1:
        return {"ok": False, "code": "QUOTA_NOT_SETTLED_ONCE",
                "committed": len(committed), "reported": len(reported),
                "checks": checks}

    document = {
        "schema": "agenthub.l01.acceptance/1",
        "client": key,
        "status": "REAL_RESULT_READY",
        "owner": str(owner).strip(),
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "result_file": str(result_file.resolve()),
        "result_sha256": _sha(result_file),
        "project": str(project_dir),
        "quota_reservation_id": result.get("quota_reservation_id"),
        "usage": result.get("usage"),
        "usage_basis": {
            "cached_input_tokens": (result.get("usage") or {}).get("cached_input_tokens"),
            "uncached_input_tokens": (result.get("usage") or {}).get("uncached_input_tokens"),
            "verified_billable_tokens": None,
            "provider_reported_cost_verified": False,
        },
        "artifacts": artifacts,
        "checks": checks,
        "model_requests": 1,
    }
    path = EVIDENCE / ("%s.json" % key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    document["evidence_path"] = str(path)
    document["evidence_sha256"] = _sha(path)
    return {"ok": True, "client": key, "evidence": document}


def load(client: str) -> dict:
    doc = _read(EVIDENCE / ("%s.json" % client))
    if doc.get("schema") != "agenthub.l01.acceptance/1":
        return {}
    if doc.get("status") != "REAL_RESULT_READY" or doc.get("model_requests") != 1:
        return {}
    path = EVIDENCE / ("%s.json" % client)
    if not path.is_file():
        return {}
    return doc


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Verify one real worker result")
    parser.add_argument("--client", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--owner", required=True)
    args = parser.parse_args(argv)
    outcome = verify(args.client, args.project, args.result, owner=args.owner)
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
    return 0 if outcome.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
