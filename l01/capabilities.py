"""Capability evidence, with an explicit line between "candidate" and "verified".

The three upstream phases describe capability differently:

* K01: real CLI discovery (version/help) but **no model request**;
* K02: a backend matrix that marks the CLI `verified_real: true`, whose cited
  evidence paths do not exist in the delivered K02 workspace;
* K03: a dispatch tier (`AUTO` / `MANUAL_REQUIRED` / `COOLDOWN` / `BLOCKED`).

`AUTO` means only that K03 would allow automatic *transport* selection.  It is
never copied into an execution-verification claim here.  A client is
`execution_verified` only when a delivered evidence file contains a completed
L01 real-worker result for that client with a run id, a RESULT_READY outcome,
and the artifact hashes to re-check.  None of the three upstream phases has
that, so every client starts at `false`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import bootstrap, runtime_probe
from . import acceptance_verify

CLIENTS = ("deepseek", "codex", "doubao", "workbuddy", "opencode", "antigravity")

K01_EVIDENCE = bootstrap.DEFAULT_K01_ROOT / "evidence" / "discovery_real_cli.json"
K02_MATRIX = bootstrap.DEFAULT_K02_ROOT / "evidence" / "capability_matrix.json"
K02_BACKEND = bootstrap.DEFAULT_K02_ROOT / "evidence" / "backend_policy.json"
K02_SESSIONS = bootstrap.DEFAULT_K02_ROOT / "evidence" / "native_session_verification.json"
K03_MANIFEST = bootstrap.DEFAULT_K03_ROOT / "K03_CAPABILITY_MANIFEST.json"


def _read(path: Path) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def sha256_file(path: Path) -> str:
    path = Path(path)
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _cite(path: Path) -> dict:
    return {
        "path": str(path),
        "exists": Path(path).is_file(),
        "sha256": sha256_file(path),
    }


def _k02_claimed_evidence() -> list[str]:
    matrix = _read(K02_MATRIX)
    out = []
    for profile in (matrix.get("profiles") or {}).values():
        out.extend(str(item) for item in (profile.get("evidence") or []))
    return out


def _missing_k02_evidence() -> list[str]:
    missing = []
    for line in _k02_claimed_evidence():
        relative = line.split(" ", 1)[0]
        if not relative.endswith((".json", ".jsonl")):
            continue
        if not (bootstrap.DEFAULT_K02_ROOT / relative).is_file():
            missing.append(relative)
    return missing


def load() -> dict:
    k01 = _read(K01_EVIDENCE)
    k02 = _read(K02_MATRIX)
    k02_backend = _read(K02_BACKEND)
    k02_sessions = _read(K02_SESSIONS)
    k03 = _read(K03_MANIFEST)
    k03_clients = {str(item.get("client_id")): item for item in
                   (k03.get("clients") or []) if isinstance(item, dict)}

    k02_missing = _missing_k02_evidence()
    k02_cli = (k02.get("profiles") or {}).get("cli") or {}
    k02_claimed = bool(k02_cli.get("verified_real"))
    k02_verified = bool(k02_claimed and not k02_missing)

    def k03_entry(client_id: str) -> dict:
        entry = k03_clients.get(client_id) or {}
        tier = str(entry.get("dispatch_tier") or "UNKNOWN").upper()
        return {
            "tier": tier,
            # This is the only meaning L01 gives K03 AUTO.
            "auto_transport_candidate": tier == "AUTO",
            "transport_choices": list(entry.get("transport_choices") or []),
            "reason_code": entry.get("dispatch_reason_code") or entry.get("reason_code"),
            "blockers": list(entry.get("blockers") or []),
            "source": _cite(K03_MANIFEST),
        }

    clients = {
        "deepseek": {
            "client_id": "deepseek",
            "adapter_id": "deepseek-worker-adapter",
            "contract": "agenthub.worker-result/1",
            "transport_candidates": ["stdio-jsonl (Claude Code compatible)"],
            "discovery": {
                "ok": bool(k01.get("ok")),
                "version": k01.get("version"),
                "flags": sorted(name for name, value in (k01.get("flags") or {}).items()
                                if value),
                "model_request": "NONE",
                "source": _cite(K01_EVIDENCE),
            },
            "execution_verified": False,
            "execution_verified_scope": "OFFLINE_FAKE_ONLY",
            "real_model_requests": 0,
            "production_eligible": False,
            "blockers": ["NO_REAL_MODEL_REQUEST_IN_K01_EVIDENCE"],
        },
        "codex": {
            "client_id": "codex",
            "adapter_id": "codex-deep-adapter",
            "contract": "agenthub.worker-result/1",
            "transport_candidates": ["cli-jsonl", "appserver-jsonrpc"],
            "backend_verified_claim": k02_claimed,
            "backend_evidence_missing": k02_missing,
            "native_sessions": {
                "present": bool(k02_sessions),
                "source": _cite(K02_SESSIONS),
            },
            "execution_verified": False,
            "execution_verified_scope": "OFFLINE_FAKE_ONLY",
            "real_model_requests": 0,
            "production_eligible": False,
            "blockers": (["K02_CLAIMED_REAL_EVIDENCE_MISSING"] if k02_missing else [])
                        + ["NO_L01_REAL_WORKER_EVIDENCE"],
        },
        "doubao": {
            "client_id": "doubao",
            # R17-B08: align the label with registry.py/matrix.py's real
            # adapter id. This is metadata only: no verified/eligible flag,
            # blocker or evidence source is changed.
            "adapter_id": "doubao-cli-adapter",
            "contract": "agenthub.worker-result/1",
            "k03": k03_entry("doubao"),
            "file_write_status": "ADVERTISED_NOT_VERIFIED",
            "execution_verified": False,
            "execution_verified_scope": "OFFLINE_FAKE_ONLY",
            "real_model_requests": 0,
            "production_eligible": False,
            "blockers": ["K03_AUTO_IS_TRANSPORT_ONLY", "FILE_WRITE_NOT_REAL_VERIFIED"],
        },
        "workbuddy": {
            "client_id": "workbuddy",
            "adapter_id": "k03b-workbuddy-adapter",
            "contract": "agenthub.worker-result/1",
            "k03": k03_entry("workbuddy"),
            "execution_verified": False,
            "execution_verified_scope": "NOT_RUN",
            "real_model_requests": 0,
            "production_eligible": False,
            "blockers": ["K03_MANUAL_REQUIRED", "CLIENT_AUTH_REQUIRED"],
        },
        "opencode": {
            "client_id": "opencode",
            "adapter_id": "k03c-opencode-adapter",
            "contract": "agenthub.worker-result/1",
            "k03": k03_entry("opencode"),
            "execution_verified": False,
            "execution_verified_scope": "NOT_RUN",
            "real_model_requests": 0,
            "production_eligible": False,
            "blockers": ["K03_COOLDOWN_FREE_QUOTA_EXHAUSTED"],
        },
        "antigravity": {
            "client_id": "antigravity-cli",
            "adapter_id": "antigravity-cli-adapter",
            "contract": "agenthub.worker-result/1",
            "transport_candidates": ["stdio-stream-json"],
            "execution_verified": False,
            "execution_verified_scope": "OFFLINE_FAKE_ONLY",
            "real_model_requests": 0,
            "production_eligible": False,
            "blockers": ["NO_L01_REAL_WORKER_EVIDENCE", "PRODUCTION_HOST_BROKER_ABSENT"],
        },
    }
    for client_id, entry in clients.items():
        probe = runtime_probe.load(client_id)
        entry["runtime_probe"] = {
            "present": bool(probe),
            "ok": bool(probe.get("ok")),
            "model_requests": int(probe.get("model_requests") or 0),
            "executable_sha256": probe.get("executable_sha256"),
            "source": _cite(runtime_probe.evidence_path(client_id, for_write=False)),
        }
        entry["runtime_verified"] = runtime_probe.valid(client_id)
        accepted = acceptance_verify.load(client_id)
        if accepted:
            # v0.4.0-preview (X05 port): a local acceptance file is NOT an
            # authorisation.  It must never flip a client to production_eligible
            # and must never clear blockers.  The evidence stays visible for
            # audit, but it is pinned to a non-authoritative scope so the old
            # "one CLI acceptance == production" path is gone.
            path = acceptance_verify.EVIDENCE / ("%s.json" % client_id)
            entry["execution_verified"] = False
            entry["execution_verified_scope"] = "LEGACY_ACCEPTANCE_NOT_AUTHORITATIVE"
            entry["real_model_requests"] = 0
            entry["production_eligible"] = False
            entry["blockers"] = list(entry.get("blockers") or []) + [
                "LEGACY_ACCEPTANCE_NOT_AUTHORITATIVE"]
            entry["legacy_acceptance_evidence"] = [{
                "path": str(path), "sha256": sha256_file(path),
                "result_sha256": accepted.get("result_sha256"),
                "quota_reservation_id": accepted.get("quota_reservation_id"),
                "authoritative": False, "production_effect": "NONE",
            }]
    return {
        "schema": "agenthub.l01.capability-evidence/1",
        "generated_from": {
            "k01": _cite(K01_EVIDENCE),
            "k02_matrix": _cite(K02_MATRIX),
            "k02_backend": _cite(K02_BACKEND),
            "k03_manifest": _cite(K03_MANIFEST),
        },
        "policy": {
            "auto_is_execution_verified": False,
            "manual_capability_json_accepted": False,
            "verified_requires": ["run_id", "RESULT_READY", "artifact_sha256", "raw_evidence"],
        },
        "clients": clients,
        "excluded": {
            "antigravity": {
                "reason": "GEMINI_MODEL_REQUEST_BUDGET_ZERO",
                "budget": {"model_requests": 0},
            },
            "task27_vendor": {
                "path": "client_integration/vendor/task27_src",
                "reason": "UNCONFIRMED_PROVENANCE_EXCLUDED_FROM_L01_RUNTIME",
            },
        },
    }


def write_registry(out_path: Path) -> dict:
    document = load()
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    return document


def assert_no_false_verification(document: dict) -> None:
    """Fail closed if a client is marked verified without reproducible evidence."""
    for client_id, entry in (document.get("clients") or {}).items():
        if entry.get("execution_verified") is True:
            evidence = entry.get("verification_evidence") or []
            if not evidence:
                raise ValueError("%s claims execution_verified without evidence" % client_id)
            for item in evidence:
                path = Path(str((item or {}).get("path") or ""))
                if not path.is_file() or not (item or {}).get("sha256"):
                    raise ValueError("%s verification evidence is missing or unhashed" % client_id)
