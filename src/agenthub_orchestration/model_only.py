"""Model-only execution port for R17-E02.

A model-only route returns text or structured JSON.  It can never promise a
project file edit; the host persists the client report as evidence under the
project state root and the result contract carries the structured value.
"""
from __future__ import annotations

import hashlib
from copy import deepcopy
from pathlib import Path

from agenthub_workers.ids import require_id
from agenthub_workers.manifest import _safe_relpath, _sensitive
from agenthub_workers.storage import path_lock, read_json

from .contracts import (ContractValidationError, REASON_CODES, make_result_contract,
                        unknown_usage, validate_task_contract)
from .control_plane import OrchestrationRouter, SharedControlPlane
from .execution_resources import MODEL_ONLY, resolve_execution_resource

TERMINAL_STATUSES = {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED",
                     "TIMEOUT", "BLOCKED", "UNCERTAIN"}


class ModelOnlyExecutor:
    """Host integration port for one bounded, no-file-edit model call."""

    def __init__(self, project: Path, *, lookup, bindings, port,
                 control_plane: SharedControlPlane | None = None):
        self.project = Path(project).resolve(strict=True)
        self.lookup = lookup
        self.bindings = bindings
        self.port = port
        self.router = OrchestrationRouter(control_plane or SharedControlPlane())

    def execute(self, task_id: str, *, caller_id: str,
                layer: str = "LIGHTWEIGHT_INVOKE") -> dict:
        from l01 import history

        require_id(task_id, "task_id")
        require_id(caller_id, "caller_id")
        with path_lock(history.history_path(self.project, task_id).with_suffix(".model_only")):
            grant = self.lookup(task_id)
            if grant is None:
                raise ContractValidationError("PERMISSION_DENIED", "no host-bound attempt")
            raw = deepcopy(grant.task)
            task = validate_task_contract(raw)
            ident, target = task["identity"], task["target"]
            if (ident["task_id"] != task_id or task["caller"]["caller_id"] != caller_id
                    or task["layer"] != layer or task["operation"] != "start"):
                raise ContractValidationError("HOST_ATTEMPT_MISMATCH", "wrong caller, layer or task")
            tier = task["authority"]["execution_tier"]
            test = tier == "TEST_ONLY"

            def result(status, reason, **kwargs):
                return make_result_contract(
                    layer=layer, operation="start", identity=ident,
                    adapter_id="model-only", model_id=target["model_id"],
                    test_only=test, budget=task["budget"], status=status,
                    reason_code=reason, **kwargs)

            decision = self.router.evaluate(raw)
            if decision["status"] != "PREPARED":
                return decision
            epoch = task["authority"]["approval_epoch"]
            if not test:
                if (not isinstance(epoch, str) or not epoch.strip()
                        or not isinstance(grant.current_epoch, str)
                        or not grant.current_epoch.strip() or epoch != grant.current_epoch):
                    return result("BLOCKED", "APPROVAL_EPOCH_REQUIRED")
            elif epoch != grant.current_epoch:
                return result("BLOCKED", "APPROVAL_EPOCH_REQUIRED")
            if tier not in ("TEST_ONLY", "LOCAL_TRUSTED_OWNER"):
                return result("BLOCKED", "PERMISSION_DENIED")

            try:
                binding = resolve_execution_resource(
                    self.bindings(), target, test_only=test,
                    expected_artifacts=task["payload"]["expected_artifacts"])
            except ContractValidationError as exc:
                return result(
                    "MANUAL_REQUIRED" if exc.reason_code == "MANUAL_ONLY" else "BLOCKED",
                    exc.reason_code, data={"binding_code": exc.reason_code})
            if binding["execution_class"] != MODEL_ONLY:
                return result("BLOCKED", "EXECUTION_CLASS_MISMATCH")
            if binding["binding_key"] != grant.service_id or raw["payload"] != task["payload"]:
                return result("BLOCKED", "HOST_ATTEMPT_MISMATCH")
            outputs = task["payload"]["expected_artifacts"]
            if outputs:
                return result("BLOCKED", "MODEL_ONLY_FILE_EDIT_FORBIDDEN")
            for name in task["payload"]["inputs"]:
                if (not isinstance(name, str) or not name
                        or _safe_relpath(name) != name or _sensitive(name)):
                    return result("BLOCKED", "INPUT_INVALID")
            if (task["budget"].get("unit", "launches") != "launches"
                    or type(task["budget"].get("max_launches")) is not int
                    or task["budget"]["max_launches"] != 1
                    or task["session_id"] is not None
                    or not 1 <= (task["timeout_seconds"] or 0) <= 600):
                return result("BLOCKED", "INPUT_INVALID")

            for entry in reversed(history.read_history(self.project, task_id)):
                if all(entry.get(k) == ident[k] for k in ("task_id", "plan_id", "step_id")):
                    if entry.get("status") == "UNCERTAIN":
                        return result("UNCERTAIN", "UNCERTAIN_REPLAY_FORBIDDEN")
                    break
            path = _attempt_path(self.project, ident)
            if path.exists():
                prior = read_json(path)
                if isinstance(prior, dict) and prior.get("allowed") is False:
                    return result("BLOCKED", "PERMISSION_DENIED")
                terminal = (prior or {}).get("terminal") or {}
                if not terminal or terminal.get("status") == "UNCERTAIN":
                    return result("UNCERTAIN", "UNCERTAIN_REPLAY_FORBIDDEN")
                return result("REJECTED", "NO_SAFE_REPLAY")

            if not test:
                from .authority import verify_authority_snapshot
                try:
                    verified = verify_authority_snapshot(
                        grant.authority_snapshot, project=self.project,
                        provider=ident["client_id"], model_id=target["model_id"],
                        service_id=grant.service_id, operation_kind="coding",
                        attempt_id=ident["attempt_id"], execution_tier=tier,
                        inputs=list(task["payload"]["inputs"]), expected_artifacts=[])
                except ContractValidationError as exc:
                    return result("BLOCKED", exc.reason_code)
                if verified.get("approval_epoch") != epoch:
                    return result("BLOCKED", "APPROVAL_EPOCH_REQUIRED")
            envelope = self.port.execute(task, binding)
            projected = _project_envelope(envelope, task, binding, result)
            if grant.on_receipt:
                grant.on_receipt(envelope)
            return projected


def _attempt_path(project: Path, ident: dict) -> Path:
    from l01 import authority
    return authority.attempt_path(dict(ident, project=project))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verified_artifacts(items, *, project: Path | None = None) -> list:
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        raw_path = str(item.get("path") or "")
        path = Path(raw_path)
        if not path.is_absolute() or not path.is_file():
            continue
        digest = _sha256(path)
        size = path.stat().st_size
        if str(item.get("sha256") or "").lower() != digest or item.get("bytes") not in (None, size):
            continue
        out.append({"path": str(path), "sha256": digest, "bytes": size})
    return out


def _reported_usage(report_usage, evidence_ref):
    if not isinstance(report_usage, dict):
        return unknown_usage()
    values = {"input_tokens": report_usage.get("input_tokens", report_usage.get("prompt_tokens")),
              "output_tokens": report_usage.get("output_tokens", report_usage.get("completion_tokens")),
              "total_tokens": report_usage.get("total_tokens")}
    if not any(v is not None for v in values.values()) or any(
            type(v) is not int or v < 0 for v in values.values() if v is not None):
        return unknown_usage()
    return {
        "state": "REPORTED",
        "input_tokens": values["input_tokens"] if type(values["input_tokens"]) is int else None,
        "output_tokens": values["output_tokens"] if type(values["output_tokens"]) is int else None,
        "total_tokens": values["total_tokens"] if type(values["total_tokens"]) is int else None,
        "cost_usd": None,
        "currency": None,
        "evidence_ref": evidence_ref,
    }


def _project_envelope(envelope, task, binding, result):
    if not isinstance(envelope, dict) or envelope.get("schema") != "agenthub.model-only-result/1":
        return result("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                      data={"code": "INVALID_MODEL_ONLY_RECEIPT"})
    status = str(envelope.get("status") or "").upper()
    if status not in TERMINAL_STATUSES:
        return result("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE")
    if envelope.get("client_id") != task["identity"]["client_id"]:
        return result("REJECTED", "CLIENT_RESULT_TASK_MISMATCH")
    if envelope.get("test_only") is not (task["authority"]["execution_tier"] == "TEST_ONLY"):
        return result("REJECTED", "UNVERIFIED_CLAIM_FORBIDDEN")
    requested = task["target"]["model_id"]
    reported = str(envelope.get("reported_model") or "UNKNOWN")
    if reported == "UNKNOWN":
        model_match = None
    else:
        model_match = reported == requested
    code = str(envelope.get("reason_code") or "WORKER_FAILURE")
    if code not in REASON_CODES:
        code = "WORKER_FAILURE"
    if status != "RESULT_READY":
        return result(status, code, session_id=envelope.get("session_id"),
                      data={"service_id": binding["binding_key"],
                            "execution_class": binding["execution_class"],
                            "model_requests": envelope.get("model_requests")})
    if model_match is not True:
        return result("REJECTED", "MODEL_MISMATCH")
    artifacts = _verified_artifacts(envelope.get("artifacts"))
    if not artifacts:
        return result("FAILED", "ARTIFACT_MISSING")
    structured = envelope.get("structured_output")
    text = envelope.get("text")
    if structured is None and not (isinstance(text, str) and text.strip()):
        return result("FAILED", "MODEL_ONLY_RESULT_INVALID")
    usage = _reported_usage(envelope.get("usage"), artifacts[0]["path"])
    return result("RESULT_READY", "OK", evidence=artifacts,
                  session_id=envelope.get("session_id"), usage=usage,
                  data={"service_id": binding["binding_key"],
                        "execution_class": binding["execution_class"],
                        "structured_output": structured,
                        "text": text,
                        "model_requests": envelope.get("model_requests"),
                        "reported_model": reported,
                        "model_match": model_match})


__all__ = ["ModelOnlyExecutor"]