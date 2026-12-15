"""Synchronous A01 start for a host-bound task. No launch state lives here."""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from agenthub_workers.ids import require_id
from agenthub_workers.manifest import _safe_relpath, _sensitive, normalize_expected_artifacts
from agenthub_workers.storage import path_lock, read_json

from .contracts import (ContractValidationError, REASON_CODES, make_result_contract,
                        validate_task_contract)
from .control_plane import OrchestrationRouter, SharedControlPlane
from .execution_resources import AGENT_RUNTIME, resolve_execution_resource
from .authority import verify_authority_snapshot


@dataclass(frozen=True)
class HostAttempt:
    """Returned only by the host's scoped lookup, never parsed from Leader JSON.

    task is the already authorized A01 document for this authenticated session.
    service_id pins the selected channel even for model-only requests. The epoch
    is the host's current epoch, independent of the one in the approved task.
    """
    task: dict
    service_id: str
    current_epoch: str | None = None
    delivery_tree: Path | None = None
    effort: str | None = None
    on_receipt: Callable[[dict], None] | None = None
    # R17-E04: the server-computed snapshot this attempt was prepared from.
    # Required for every non-TEST_ONLY execution; verified against live
    # grants immediately before a worker may be launched.
    authority_snapshot: dict | None = None


class WorkerExecutor:
    """Host integration port. Bind one project and authenticated session per instance.

    lookup must return only permitted attempts from the host, or None. A01
    authority claims alone are never a grant. Bindings are read at dispatch.
    Test workers still require L01 authorization. Owner workers additionally
    use the same policy, lease and daily admission path as CLI/MCP.
    """

    def __init__(self, project: Path, *, lookup: Callable[[str], HostAttempt | None],
                 bindings: Callable[[], dict], control_plane: SharedControlPlane,
                 test_owner_admission: bool = False):
        self.project = Path(project).resolve(strict=True)
        self.lookup = lookup
        self.bindings = bindings
        self.test_owner_admission = bool(test_owner_admission)
        self.router = OrchestrationRouter(control_plane)

    @staticmethod
    def start_admitted_unit(port, prepared, *, bindings, target, snapshot, attempt_id, outputs):
        """Only the isolated supervisor owns a prepared synthetic Broker launch."""
        binding = resolve_execution_resource(bindings, target, test_only=True,
                                             expected_artifacts=outputs)
        if (port.evidence_tier != "LOCAL_PROCESS_ONLY"
                or binding["execution_class"] != AGENT_RUNTIME or not binding.get("synthetic")
                or snapshot.get("execution_tier") != "TEST_ONLY"
                or snapshot.get("permission_state") != "VERIFIED"
                or snapshot.get("attempt_id") != attempt_id
                or snapshot.get("service_id") != binding["binding_key"]
                or snapshot.get("provider") != target["client_id"]
                or snapshot.get("model_id") != target["model_id"]):
            raise ContractValidationError("PERMISSION_DENIED", "unit binding changed")
        return port.start(prepared)

    def execute(self, task_id: str, *, caller_id: str, layer: str = "LIGHTWEIGHT_INVOKE") -> dict:
        from l01 import authority, history

        require_id(task_id, "task_id")
        require_id(caller_id, "caller_id")
        # Serialize the lookup and daily admission across both layers. The
        # lock carries no state; the existing L01 gate is the durable claim.
        with path_lock(history.history_path(self.project, task_id).with_suffix(".dispatch")):
            grant = self.lookup(task_id)
            if not isinstance(grant, HostAttempt):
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
                    layer=layer, operation="start", identity=ident, adapter_id="l01",
                    model_id=target["model_id"], test_only=test, budget=task["budget"],
                    service_id=None if test else grant.service_id,
                    project_root=str(self.project),
                    approval_epoch=epoch if not test else None,
                    status=status, reason_code=reason, **kwargs)

            decision = self.router.evaluate(raw)
            if decision["status"] != "PREPARED":
                return decision
            epoch = task["authority"]["approval_epoch"]
            # 权威门控：非 TEST_ONLY 执行要求两侧 epoch 均为非空字符串且相等。
            # None == None 不再构成通过（B07 F8 根因）。
            if not test:
                if (not isinstance(epoch, str) or not epoch.strip()
                        or not isinstance(grant.current_epoch, str) or not grant.current_epoch.strip()
                        or epoch != grant.current_epoch):
                    return result("BLOCKED", "APPROVAL_EPOCH_REQUIRED")
            if layer == "FULL_GOVERNANCE":
                # N02 online handoffs still require their dedicated runner.
                # Never treat a read-only Task Center row as an atomic claim.
                if not test:
                    return result("BLOCKED", "PERMISSION_DENIED", reason_detail="online runner required")
                if grant.current_epoch != epoch:
                    return result("BLOCKED", "APPROVAL_EPOCH_REQUIRED")
                center = self.router.control_plane.task_center
                record = center.get_task(task_id) if center else None
                if not record or record.get("state") != "APPROVED":
                    return result("BLOCKED", "PERMISSION_DENIED")
            elif epoch != grant.current_epoch:
                return result("BLOCKED", "APPROVAL_EPOCH_REQUIRED")
            if tier not in ("TEST_ONLY", "LOCAL_TRUSTED_OWNER"):
                return result("BLOCKED", "PERMISSION_DENIED")
            verified_snapshot = None
            if not test:
                # R17-E04: an epoch string alone is not an approval.  The
                # server-computed snapshot must re-verify against the live
                # signed grant for this exact project/provider/model/channel.
                if not isinstance(grant.authority_snapshot, dict):
                    return result("BLOCKED", "AUTHORITY_SNAPSHOT_REQUIRED")
                try:
                    verified_snapshot = verify_authority_snapshot(
                        grant.authority_snapshot, project=self.project,
                        provider=ident["client_id"], model_id=target["model_id"],
                        service_id=grant.service_id, operation_kind="coding",
                        attempt_id=ident["attempt_id"], execution_tier=tier,
                        inputs=list(task["payload"]["inputs"]),
                        expected_artifacts=list(task["payload"]["expected_artifacts"]),
                    )
                except ContractValidationError as exc:
                    code = exc.reason_code if exc.reason_code in REASON_CODES else \
                        "AUTHORITY_SNAPSHOT_INVALID"
                    return result("BLOCKED", code,
                                  data={"authority_code": exc.reason_code,
                                        "authority_detail": str(exc)[:500]})
                if verified_snapshot.get("approval_epoch") != epoch:
                    return result("BLOCKED", "APPROVAL_EPOCH_REQUIRED")
            try:
                binding = resolve_execution_resource(
                    self.bindings(), target, test_only=test,
                    expected_artifacts=task["payload"]["expected_artifacts"])
            except ContractValidationError as exc:
                return result("BLOCKED", "RESOURCE_NOT_READY", data={"binding_code": exc.reason_code})
            if binding.get("execution_class") != AGENT_RUNTIME:
                return result("BLOCKED", "EXECUTION_CLASS_MISMATCH")
            if binding["binding_key"] != grant.service_id or raw["payload"] != task["payload"]:
                return result("BLOCKED", "HOST_ATTEMPT_MISMATCH")

            # A new run_id cannot silently retry a step with an unresolved outcome.
            for entry in reversed(history.read_history(self.project, task_id)):
                if all(entry.get(k) == ident[k] for k in ("task_id", "plan_id", "step_id")):
                    if entry.get("status") == "UNCERTAIN":
                        return result("UNCERTAIN", "UNCERTAIN_REPLAY_FORBIDDEN")
                    break
            path = authority.attempt_path(dict(ident, project=self.project))
            if path.exists():
                prior = read_json(path)
                if isinstance(prior, dict) and prior.get("allowed") is False:
                    return result("BLOCKED", "PERMISSION_DENIED")
                terminal = (prior or {}).get("terminal") or {}
                if not terminal or terminal.get("status") == "UNCERTAIN":
                    return result("UNCERTAIN", "UNCERTAIN_REPLAY_FORBIDDEN")
                return result("REJECTED", "NO_SAFE_REPLAY")
            try:
                request = self._request(task, binding, test)
            except (ValueError, OSError) as exc:
                return result("BLOCKED", "DISPATCH_BLOCKED", data={"code": type(exc).__name__})
            try:
                if grant.effort:
                    request["reasoning_effort"] = grant.effort
                kwargs = {"delivery_tree": grant.delivery_tree} if grant.delivery_tree else {}
                if test and not self.test_owner_admission:
                    # Product TEST_ONLY unit fixtures keep the direct bridge
                    # path: they never charge an owner daily budget.
                    from l01 import bridge
                    worker = bridge.execute_step(request, **kwargs)
                else:
                    # Owner admissions and the E03 synthetic host share the
                    # real daily-admission path so budget, refunds, and the
                    # launch ledger are exercised end to end.
                    from .dispatch import execute_owner_step
                    worker = execute_owner_step(request, **kwargs)
                projected = _project_result(worker, request, result, grant.service_id,
                                            project=self.project,
                                            snapshot=verified_snapshot if not test else None,
                                            approval_epoch=epoch)
                if grant.on_receipt:
                    grant.on_receipt(worker)
                return projected
            except Exception as exc:
                # A lost acknowledgement or invalid receipt is never retried.
                return result("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                              data={"code": type(exc).__name__})

    def _request(self, task, binding, test):
        from agenthub_workers import provider_cli
        from l01 import registry

        ident, payload = task["identity"], task["payload"]
        client, model = ident["client_id"], task["target"]["model_id"]
        key = registry.ALIASES.get(client)
        if not key or not model or any("/" in ident[k] for k in ("run_id", "attempt_id")):
            raise ValueError("invalid worker identity")
        if (task["budget"].get("unit", "launches") != "launches"
                or type(task["budget"].get("max_launches")) is not int
                or task["budget"]["max_launches"] != 1 or task["session_id"] is not None
                or not 1 <= (task["timeout_seconds"] or 0) <= 600):
            raise ValueError("requires one bounded stateless launch")
        inputs, outputs = payload["inputs"], payload["expected_artifacts"]
        for name in inputs + outputs:
            if not isinstance(name, str) or not name or _safe_relpath(name) != name or _sensitive(name):
                raise ValueError("unsafe path")
        normalize_expected_artifacts(outputs)
        if not test:
            runtime = binding["agent_runtime"]
            if (client not in ("codex", "antigravity-cli")
                    and runtime.get("authorization_mode") != "host_authorization"):
                raise ValueError("no matching owner adapter")
            if runtime["adapter_id"] not in (client, registry.spec(client).adapter_id):
                raise ValueError("no matching owner adapter")
            mode = runtime.get("authorization_mode") or (
                "provider_preflight"
                if runtime.get("adapter_execution_tier") == "LOCAL_TRUSTED_OWNER"
                or str(runtime.get("adapter_real_status") or "").upper() == "VERIFIED_REAL_REQUEST"
                else "host_authorization")
            if mode == "provider_preflight":
                if client not in ("codex", "antigravity-cli"):
                    raise ValueError("provider preflight does not support this client")
                auth = provider_cli.inspect_project_authorization(
                    self.project, client, key, model, operation_kind="coding",
                    inputs=inputs, expected_artifacts=outputs)
                if auth.get("authorized") is not True:
                    raise ValueError("owner authorization unavailable")
            else:
                if binding.get("host_authorization", {}).get("agent_runtime") is not True:
                    raise ValueError("host authorization unavailable")
        return dict(ident, project=str(self.project), agent=key, role="execute", origin="cli",
                    entrypoint="cli", model=model, operation_kind="coding", retry_policy="FORBIDDEN",
                    execution_tier=task["authority"]["execution_tier"], budget=task["budget"],
                    prompt=payload["prompt"], timeout_seconds=task["timeout_seconds"],
                    inputs=provider_cli._resolve_project_inputs(self.project, inputs),
                    expected_artifacts=outputs)


def _project_result(worker, request, result, service_id, *, project=None, snapshot=None,
                    approval_epoch=None):
    """L01 flat receipts differ from WorkerAdapter envelopes despite the schema name."""
    from l01 import registry

    from .authority import authority_block
    from .usage import build_usage_accounting

    status = worker["status"]
    if (worker.get("schema") != "agenthub.worker-result/1"
            or any(worker.get(k) != request[k] for k in
                   ("task_id", "plan_id", "step_id", "run_id", "attempt_id"))
            or worker.get("client_id") != registry.spec(request["client_id"]).client_id
            or worker.get("test_only") is not (request["execution_tier"] == "TEST_ONLY")
            or worker.get("requested_model") != request["model"]
            or status not in {"BLOCKED", "REJECTED", "FAILED", "CANCELLED", "TIMEOUT",
                              "UNCERTAIN", "RESULT_READY"}):
        raise ValueError("invalid L01 receipt")
    reason = worker.get("reason_code")
    code = reason if reason in REASON_CODES else "WORKER_FAILURE"
    if status == "BLOCKED" and code == "WORKER_FAILURE":
        code = "DISPATCH_BLOCKED"
    if status == "RESULT_READY" and worker.get("model_match") is False:
        status, code = "REJECTED", "MODEL_MISMATCH"
    artifacts = worker.get("artifacts") or []
    if status == "RESULT_READY":
        verified = {a["path"] for a in artifacts if a.get("sha256") and a.get("bytes") is not None}
        if worker.get("launch_started") is not True or not set(request["expected_artifacts"]) <= verified:
            raise ValueError("incomplete success receipt")
        code = "OK"
    # L01 token counters are client reports, not independently metered usage.
    reported = worker.get("usage")
    counters = {k: reported[k] for k in ("input_tokens", "output_tokens", "total_tokens")
                if isinstance(reported, dict) and type(reported.get(k)) is int and reported[k] >= 0}
    test = request["execution_tier"] == "TEST_ONLY"
    daily_after = None
    if snapshot and snapshot.get("auth_source") == "trust_root":
        grant = snapshot.get("grant") or {}
        try:
            from agenthub_workers import trust_policy
            daily_after = trust_policy.inspect_daily_budget(
                str(grant.get("grant_id") or ""),
                int(grant.get("daily_auto_limit") or 1))
        except Exception:
            daily_after = None
    accounting = build_usage_accounting(
        receipt=worker, test_only=test, adapter_kind=request["client_id"],
        settlement=worker.get("quota_settlement"), daily_budget=daily_after)
    attestation = None
    if not test and worker.get("launch_started") is True and project is not None:
        try:
            from .evidence import issue_execution_attestation
            attestation = issue_execution_attestation(
                identity=request, project_root=project,
                execution_tier=request["execution_tier"],
                approval_epoch=approval_epoch, result_status=status,
                artifacts=artifacts, model_id=request["model"], service_id=service_id,
            )
        except Exception:
            # Evidence is never fabricated: an unsigned result stays UNVERIFIED.
            attestation = None
    authority = authority_block(snapshot) if snapshot else None
    kwargs = {"attestation": attestation} if attestation is not None else {}
    return result(status, code, evidence=artifacts, session_id=worker.get("session_id"),
                  ext={"usage_accounting": accounting, "authority": authority},
                  data={"service_id": service_id, "worker_code": reason,
                        "reported_usage": counters or None,
                        "reported_model": worker.get("reported_model") or "UNKNOWN",
                        "model_match": worker.get("model_match"),
                        "reservation_id": worker.get("quota_reservation_id"),
                        "launch_started": worker.get("launch_started"),
                        "authority": authority,
                        "attestation_status": "SIGNED" if attestation else (
                            "TEST_ONLY" if test else "UNAVAILABLE")},
                  **kwargs)
