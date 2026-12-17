"""AgentHub V1.0 personal mainline: durable task state, DAG, budget, review gate.

This module is the only source of task truth.  The CLI and the local panel both
call it.  Process execution is delegated to the Host Launch Broker through
personal/workers/bridge.py; there is no second synthetic scheduler.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import importlib
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from personal.state_lock import state_lock, atomic_write_json

# v0.3.0: the shared state lock lives in the core itself.  N02/N04 entry
# points check this marker and skip their legacy runtime monkeypatch.
STATE_SERIALIZATION = "core/1"

ROOT = Path(__file__).resolve().parents[2]
PERSONAL = Path(__file__).resolve().parent
ENGINE = ROOT / "src" / "engine"
STATE_NAME = ".agenthub_personal"
SCHEMA = "agenthub.personal.state/1"
MODE = "PERSONAL_LOCAL"
_L01_WORKERS = frozenset({"deepseek", "codex-deep", "doubao-k03",
                          "workbuddy-k03", "opencode-k03"})
_L01_WORKER_ALIASES = {
    "deepseek": "deepseek", "codex": "codex-deep",
    "codex-deep": "codex", "doubao": "doubao",
    "doubao-k03": "doubao", "workbuddy": "workbuddy",
    "workbuddy-k03": "workbuddy", "opencode": "opencode",
    "opencode-k03": "opencode"}

def _is_l01_agent(project, agent):
    if agent in _L01_WORKERS:
        return True
    target = _L01_WORKER_ALIASES.get(agent)
    if not target:
        return False
    root = Path(project) / STATE_NAME / "workers"
    return any((root / (name + ".json")).exists()
               for name in (agent, target))
# 真实模型步骤常常超过 Broker 事实的 120s 默认有效期；个人版在进程入口处
# 统一放开到 1800s（仍需在 launch_broker 被导入之前设置）。这是生命周期参数，
# 不改 Broker 的签名/校验语义。
os.environ.setdefault("AGENTHUB_FACT_TTL_SECONDS", "1800")
ANTIGRAVITY_NO_CONTEXT = "当前会话无合法 Antigravity 上下文，不可用；未从其他进程提取凭据"
_ANTIGRAVITY_ENV = ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_PROJECT_ID")

_LOCK = threading.RLock()

# The native CLI may self-update on launch, which would silently invalidate the
# pinned SHA-256.  Disable that behavior for every AgentHub child process; this
# is an environment flag, not a modification of the CLI installation itself.
os.environ.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _engine_helpers():
    """Reuse the RC2 baseline helpers instead of reimplementing hashing."""
    if str(ENGINE) not in sys.path:
        sys.path.insert(0, str(ENGINE))
    try:
        from plan_handlers import sha256_file, write_json  # type: ignore
        return sha256_file, write_json
    except Exception:
        import hashlib

        def fallback_sha256_file(path):
            h = hashlib.sha256()
            with Path(path).open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            return h.hexdigest()

        def fallback_write_json(path, payload):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        return fallback_sha256_file, fallback_write_json


sha256_file, write_json = _engine_helpers()


def _bridge():
    if "personal.workers.bridge" in sys.modules:
        return sys.modules["personal.workers.bridge"]
    module_path = PERSONAL / "workers" / "bridge.py"
    if not module_path.is_file():
        raise RuntimeError("Launch Broker bridge not installed: personal/workers/bridge.py")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    return importlib.import_module("personal.workers.bridge")


def _clients():
    path = PERSONAL / "clients" / "registry.py"
    if not path.is_file():
        return None
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        return importlib.import_module("personal.clients.registry")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Antigravity (TASK33) integration.  The eight-method adapter lifecycle runs
# against the same Host Launch Broker; the result is converted back to the
# existing bridge result shape, so ``_apply_result`` remains the only business
# state writer.  No second business state source is introduced.
# ---------------------------------------------------------------------------

def _antigravity_context() -> dict:
    """Native agy.exe first; desktop ConversationService as optional fallback.

    No ``ANTIGRAVITY_*`` variable is required for the native CLI. Discovery is
    read-only; the SHA-256 pin comes from the project config, not from an
    environment variable that a plain PowerShell session would not have.
    """
    agy = None
    actual_sha = ""
    agy_src = ROOT / "antigravity" / "src"
    if agy_src.is_dir() and str(agy_src) not in sys.path:
        sys.path.insert(0, str(agy_src))
    try:
        from antigravity_worker import discovery as agy_discovery  # type: ignore
        agy_path = agy_discovery.locate_agy_cli()
        if agy_path is not None:
            agy = str(agy_path)
            actual_sha = sha256_file(agy).lower()
    except Exception:
        agy = shutil.which("agy")
        actual_sha = sha256_file(agy).lower() if agy else ""
    pin = ""
    model = "gemini-4-hydrogen-medium"
    try:
        from agenthub_workers.provider_config import get_provider_override, is_valid_sha256
        override = get_provider_override("antigravity-cli")
        if is_valid_sha256(override.get("executable_sha256")):
            pin = str(override["executable_sha256"]).strip().lower()
        if override.get("model"):
            model = str(override["model"])
    except Exception:
        pass
    try:
        clients = json.loads((ROOT / "adapters" / "client_integration" / "configs" / "clients.json").read_text(encoding="utf-8"))
        if not pin:
            pin = str((clients.get("antigravity-cli") or {}).get("executable_sha256") or "").strip().lower()
        if model == "gemini-4-hydrogen-medium" and (clients.get("antigravity-cli") or {}).get("model"):
            model = str((clients.get("antigravity-cli") or {}).get("model"))
    except Exception:
        pass
    pin_ok = bool(agy) and len(pin) == 64 and actual_sha == pin
    if agy and pin_ok:
        return {
            "context_ok": True,
            "mode": "cli",
            "executable": agy,
            "executable_sha256": actual_sha,
            "sha256_pin": pin,
            "env_presence": {"agy_cli_installed": True, "sha256_pin_present": bool(pin)},
            "missing": [],
            "block_reason_code": None,
            "reason_detail": "原生 agy.exe 可用且 SHA-256 已固定；无需 ANTIGRAVITY_* 环境变量",
            "model": model,
        }
    if agy and not pin_ok:
        return {
            "context_ok": False, "mode": "cli", "executable": agy,
            "executable_sha256": actual_sha, "sha256_pin": pin,
            "env_presence": {"agy_cli_installed": True, "sha256_pin_present": bool(pin)},
            "missing": ["agy.exe SHA-256"], "block_reason_code": "AGY_CLI_SHA_MISMATCH",
            "reason_detail": "agy.exe 的 SHA-256 与固定值不一致，fail-closed",
            "model": model,
        }
    # Optional desktop fallback only when the user explicitly selects it.
    present = {name: bool(os.environ.get(name, "").strip()) for name in _ANTIGRAVITY_ENV}
    missing = [name for name, value in present.items() if not value]
    if not missing:
        return {
            "context_ok": True, "mode": "session", "env_presence": present,
            "missing": [], "block_reason_code": None,
            "reason_detail": "桌面 ConversationService 会话上下文存在（可选回退路径）",
            "model": model,
        }
    return {
        "context_ok": False,
        "mode": "session",
        "env_presence": present,
        "missing": missing,
        "block_reason_code": "AGY_CLI_NOT_INSTALLED",
        "reason_detail": (
            "未找到原生 agy.exe；桌面 ConversationService 回退需要 "
            + ", ".join(missing) if missing else ANTIGRAVITY_NO_CONTEXT
        ),
        "model": model,
    }


def _antigravity_integration():
    """Import TASK33 broker factories from the in-tree ``antigravity/`` package."""
    src = ROOT / "antigravity" / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from antigravity_worker import broker_integration  # type: ignore
    return broker_integration


def _safe_artifact_path(base: Path, relative: str) -> Path | None:
    """Resolve an artifact path strictly inside ``base`` (no traversal/links)."""
    try:
        root = Path(base).resolve()
        target = (root / relative).resolve()
        target.relative_to(root)
        return target
    except (OSError, ValueError):
        return None


def _antigravity_task(request: dict, client_id: str) -> dict:
    contract_path = Path(str(request.get("cwd") or "")) / "inputs" / "contract.md"
    task = {
        "leader_task_id": request["leader_task_id"],
        "plan_id": request["plan_id"],
        "step_id": request["step_id"],
        "run_id": request["run_id"],
        "attempt_id": request["attempt_id"],
        "task_id": request["task_id"],
        "client_id": client_id,
        "prompt": request["prompt"],
        "inputs": [str(contract_path)] if contract_path.is_file() else [],
        "expected_artifacts": list(request["expected_artifacts"]),
        "role": request.get("role"),
        "project_path": request.get("project"),
        "cwd": request.get("cwd"),
        "real_mode": True,
        "execution_tier": request.get("execution_tier"),
        "budget": {"unit": "launches", "max_launches": 1},
        "project_id": os.environ.get("ANTIGRAVITY_PROJECT_ID", ""),
        "timeout_seconds": request.get("timeout_seconds"),
        "routing_profile": request.get("routing_profile"),
    }
    if request.get("model"):
        task["model"] = request["model"]
    if request.get("effort"):
        task["effort"] = request["effort"]
    if request.get("session_id"):
        task["session_id"] = request["session_id"]
    return task


def _review_text(document: dict) -> str:
    """从只读审查会话里取出模型最终文本（用于生成独立审查报告）。"""
    report = document.get("client_report") or {}
    for key in ("text", "assistant_text", "output", "detail"):
        value = report.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in ("output", "text"):
        value = document.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _synthesize_review_report(run_root: Path, document: dict, task: dict) -> Path | None:
    """审查步骤的产物由宿主落盘，模型只读，不改被审查代码。

    `antigravity-cli-review` 预设使用 ``--mode plan``（只读），模型不会写文件，
    因此声明产物必然缺失。这里把模型在只读会话里的最终文本写成独立审查报告，
    并在文件头标注来源；被审查的代码文件一个字节都不会被这个步骤改动。
    """
    if str(task.get("role") or "").lower() not in {"review", "independent_review"}:
        return None
    rel = next((str(p) for p in (task.get("expected_artifacts") or [])
                if str(p).lower().endswith(".md")), None)
    if not rel:
        return None
    text = _review_text(document)
    if not text:
        return None
    target = _safe_artifact_path(run_root / "outputs", rel)
    if target is None:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# 独立审查报告（只读会话生成）\n\n"
        "- 生成方式：宿主从只读审查会话（`--mode plan`）的最终文本落盘，模型未写文件、未修改被审查代码。\n"
        "- 步骤：%s（%s）\n"
        "- 会话：%s\n\n---\n\n" % (
            task.get("step_id"), task.get("role"),
            (document.get("launch") or {}).get("conversation_id") or document.get("session_id") or "UNKNOWN"))
    target.write_text(header + text + "\n", encoding="utf-8")
    return target


def _antigravity_verify(project: Path, state_root: Path, task: dict,
                        artifacts_before: dict | None = None) -> tuple[dict, list]:
    """Validate every Antigravity output, then publish the batch atomically."""
    from agenthub_workers.ids import run_dir_name  # type: ignore

    run_root = Path(state_root) / "runs" / run_dir_name(task)
    state_file = run_root / "state.json"
    document = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
    synthesized = _synthesize_review_report(run_root, document, task)
    launch = document.get("launch") or {}
    conv_id = launch.get("conversation_id") or document.get("session_id")
    session_id = document.get("session_id")
    raw_records = (document.get("artifacts") or {}).get("artifacts") or []
    by_path = {str(item.get("path")): item for item in raw_records if isinstance(item, dict)}
    declared = [str(p) for p in (task.get("expected_artifacts") or [])]
    artifacts: list[dict] = []
    commit_records: list[dict] = []
    all_verified = bool(declared)
    for rel in declared:
        record = by_path.get(rel) or {}
        entry: dict = {"path": rel, "sha256": None, "present": False, "verified": False}
        source = _safe_artifact_path(run_root / "outputs", rel)
        is_synthesized = synthesized is not None and source == synthesized
        if source is None:
            entry["reason"] = "ARTIFACT_PATH_ESCAPE"
        elif not source.is_file() or source.is_symlink():
            entry["reason"] = record.get("reason") or "ARTIFACT_MISSING"
        else:
            digest = sha256_file(source)
            reported = record.get("sha256")
            verified = is_synthesized or record.get("verified") is True
            if reported and str(reported).lower() != digest.lower():
                verified = False
                entry["reason"] = "ARTIFACT_HASH_MISMATCH"
            elif not verified:
                entry["reason"] = record.get("reason") or "ARTIFACT_VALIDATION_FAILED"
            else:
                entry.update({"sha256": digest, "present": True, "verified": True})
                commit_records.append({"path": rel, "sha256": digest})
                if is_synthesized:
                    entry["synthesized_by"] = "host_readonly_review"
                    entry["code_modified"] = False
            if not verified:
                entry["present"] = True
                entry["sha256"] = digest
        if not entry["verified"]:
            all_verified = False
        artifacts.append(entry)

    artifact_error = None
    if all_verified and len(commit_records) == len(declared):
        from personal.workers import codex_bridge
        before = artifacts_before or codex_bridge._expected_before(Path(project), declared)
        _, artifact_error = codex_bridge._sync_artifacts(Path(project), run_root,
                                                         commit_records, before)
        if artifact_error:
            all_verified = False
            for item in artifacts:
                item["verified"] = False
                item["reason"] = artifact_error
            codex_bridge._quarantine_artifact_outputs(run_root, artifact_error)
    else:
        from personal.workers import codex_bridge
        codex_bridge._quarantine_artifact_outputs(run_root, "ARTIFACT_BATCH_VALIDATION_FAILED")
    verification = {
        "schema": "agenthub.antigravity.verification/1",
        "conversation_id": conv_id,
        "session_id": session_id,
        "conversation_id_consistent": bool(conv_id) and conv_id == session_id,
        "model_requested": (document.get("request") or {}).get("model_id")
                            or ((document.get("client_report") or {}).get("requested_model"))
                            or "UNKNOWN",
        "model_observed": ((document.get("client_report") or {}).get("reported_model")) or "UNKNOWN",
        "usage": (document.get("client_report") or {}).get("usage"),
        "num_turns": (document.get("client_report") or {}).get("num_turns"),
        "artifacts_verified": all_verified,
        "artifact_error": artifact_error,
        "review_report_synthesized": synthesized is not None,
        "adapter_status": document.get("status"),
        "adapter_reason_code": document.get("reason_code"),
    }
    return verification, artifacts


def _antigravity_to_result(run_result: dict, project: Path, state_root: Path, task: dict,
                           mode: str = "session", artifacts_before: dict | None = None) -> dict:
    """Convert the eight-method run into the one bridge result vocabulary."""
    final = str(run_result.get("final_status") or "UNCERTAIN").upper()
    status_map = {
        "RESULT_READY": "RESULT_READY", "CANCELLED": "CANCELLED",
        "BLOCKED": "BLOCKED", "REJECTED": "REJECTED", "FAILED": "REJECTED",
        "TIMEOUT": "TIMEOUT", "UNCERTAIN": "UNCERTAIN", "UNKNOWN": "UNCERTAIN",
        "PREPARED": "UNCERTAIN", "RUNNING": "UNCERTAIN",
    }
    status = status_map.get(final, "UNCERTAIN")
    reason_code = final
    ops = run_result.get("operations") or []
    for brief in reversed(ops):
        if str(brief.get("status") or "").upper() == final:
            reason_code = brief.get("reason_code") or final
            break
    if status != "TIMEOUT" and any(
        str(op.get("operation") or "") == "cancel"
        and str(op.get("status") or "").upper() == "CANCELLED"
        for op in ops
    ):
        if _stop_requested(project):
            status = "CANCELLED"
            reason_code = "CANCELLED"
        else:
            status = "TIMEOUT"
            reason_code = "TIMEOUT"
    verification, artifacts = _antigravity_verify(project, state_root, task, artifacts_before)
    if status == "RESULT_READY":
        if verification["conversation_id"] is None:
            status, reason_code = "UNCERTAIN", "CONVERSATION_ID_MISSING"
        elif not verification["conversation_id_consistent"]:
            status, reason_code = "UNCERTAIN", "CONVERSATION_ID_MISMATCH"
        elif not verification["artifacts_verified"]:
            status, reason_code = "REJECTED", verification.get("artifact_error") or "ARTIFACT_MISSING"
    model_observed = verification.get("model_observed") or "UNKNOWN"
    return {
        "status": status,
        "reason_code": reason_code,
        "reason_detail": f"antigravity final_status={final}; model_requested="
                         f"{verification.get('model_requested')}; model_observed={model_observed}",
        "artifacts": artifacts,
        "antigravity_verification": verification,
        "stdout_sha256": "", "stderr_sha256": "",
        "launch_fact": None, "outcome_fact": None,
        "duration_seconds": run_result.get("duration_seconds"),
    }


def _antigravity_profile_for(step: dict) -> str:
    role = str(step.get("role") or "").strip().lower()
    return {
        "implement": "fast_implementation",
        "complex_coding": "complex_coding",
        "architect": "complex_coding",
        "review": "independent_review",
        "independent_review": "independent_review",
        "test": "testing_and_repair",
        "tests": "testing_and_repair",
        "repair": "testing_and_repair",
        "testing_and_repair": "testing_and_repair",
    }.get(role, "fast_implementation")


def _antigravity_client_for(profile: str) -> str:
    return {
        "fast_implementation": "antigravity-cli",
        "complex_coding": "antigravity-cli-complex",
        "independent_review": "antigravity-cli-review",
        "testing_and_repair": "antigravity-cli-test",
    }.get(profile, "antigravity-cli")


def _stop_requested(project: Path) -> bool:
    if (project / ".agenthub_personal" / "stop.request").is_file():
        return True
    try:
        return bool(load_state(project)["control"].get("stop_requested"))
    except Exception:
        return False


def _brief(env: dict) -> dict:
    report = (env.get("data") or {}).get("client_report") or {}
    return {
        "operation": env.get("operation"),
        "status": env.get("status"),
        "reason_code": env.get("reason_code"),
        "session_id": env.get("session_id"),
        "requested_model": report.get("requested_model") or env.get("model_id"),
        "reported_model": report.get("reported_model") or "unknown",
    }


def _antigravity_quota_client(request: dict) -> str:
    cid = str(request.get("antigravity_client_id") or "antigravity").lower()
    return "antigravity-cli" if "cli" in cid else "antigravity"


def _antigravity_guard(project: Path, request: dict) -> dict | None:
    """Reserve quota before the native adapter can send a model request.

    RC1.2 fail-closed contract: any import/authorization/quota failure produces
    a BLOCKED result.  Returning ``None`` here used to let the caller continue
    to a real adapter with no reservation at all.
    """
    def _blocked_guard(code: str, detail: str) -> dict:
        return {"blocked": {
            "status": "BLOCKED", "reason_code": code,
            "reason_detail": detail, "error": detail, "output": detail,
            "artifacts": [],
        }}

    try:
        from personal import authorization, quota
    except Exception as exc:  # noqa: BLE001 - guard must never fail open
        return _blocked_guard("QUOTA_UNAVAILABLE",
                              "quota guard unavailable: %s: %s" % (type(exc).__name__, exc))
    client = _antigravity_quota_client(request)
    origin = str(request.get("origin") or request.get("entrypoint") or "antigravity")
    try:
        preflight = authorization.evaluate(
            project=project, client=client,
            entrypoint=str(request.get("entrypoint") or "antigravity"),
            role=str(request.get("role") or "execute"),
            model=request.get("model"), origin=origin)
    except Exception as exc:  # noqa: BLE001 - fail closed before ledger access
        return _blocked_guard("AUTHORIZATION_UNAVAILABLE",
                              "authorization preflight failed: %s: %s" % (type(exc).__name__, exc))
    if not preflight.get("allowed"):
        reason = str(preflight.get("reason") or preflight.get("code")
                     or "AUTHORIZATION_DENIED")
        return _blocked_guard(str(preflight.get("code") or "AUTHORIZATION_DENIED"), reason)
    try:
        circuit = quota.circuit_allow(project, client)
    except Exception as exc:  # noqa: BLE001 - fail closed on guard errors
        return _blocked_guard("CIRCUIT_CHECK_UNAVAILABLE",
                              "circuit check failed: %s: %s" % (type(exc).__name__, exc))
    if not circuit.get("allowed"):
        message = ("%s circuit %s (%s), retry_after=%s" % (
            client, circuit.get("state"), circuit.get("reason"),
            circuit.get("retry_after")))
        return {"blocked": {
            "status": "BLOCKED", "reason_code": "CLIENT_CIRCUIT_OPEN",
            "reason_detail": message, "error": message, "output": message,
            "artifacts": [],
        }}
    try:
        decision = quota.acquire(
            entrypoint=str(request.get("entrypoint") or "antigravity"),
            project=project, client=client, model=request.get("model"),
            role=str(request.get("role") or "execute"),
            task_id=request.get("task_id"), step_id=request.get("step_id"),
            origin=origin)
    except Exception as exc:  # noqa: BLE001 - fail closed on guard errors
        return _blocked_guard("QUOTA_GUARD_ERROR",
                              "quota acquire failed: %s: %s" % (type(exc).__name__, exc))
    if not decision.get("allowed"):
        message = "quota denied: %s" % (decision.get("reason_detail")
                                        or decision.get("reason_code"))
        return {"blocked": {
            "status": "BLOCKED",
            "reason_code": str(decision.get("reason_code") or "QUOTA_DENIED"),
            "reason_detail": message, "error": message, "output": message,
            "artifacts": [],
        }}
    return {"decision": decision, "project": project, "client": client}


def _settle_antigravity_guard(guard: dict | None, status: str | None,
                              *, launch_evidence: bool | None = None,
                              usage: dict | None = None,
                              observed_model: str | None = None,
                              session_id: str | None = None) -> None:
    """Settle one native reservation by outcome *and* launch evidence.

    UNCERTAIN is the explicit no-guess class: the reservation is kept durable
    until a human reconciles it.  FAILED/REJECTED/CANCELLED are split by actual
    start evidence -- a failure after ``adapter.start()`` consumed a model call
    and must not silently hand the budget back.
    """
    if not guard or "decision" not in guard:
        return
    try:
        from personal import quota
    except Exception:
        return
    state = str(status or "UNCERTAIN").upper()
    launched = bool(guard.get("launched")) if launch_evidence is None else bool(launch_evidence)
    if state == "RESULT_READY":
        quota.complete(guard["decision"], usage=usage,
                       observed_model=observed_model, session_id=session_id)
        quota.circuit_success(guard["project"], guard["client"])
        return
    if state not in {"BLOCKED", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT"}:
        # UNCERTAIN / ERROR: keep the reservation; a model call may have started.
        if launched:
            quota.uncertain(guard["decision"])
        quota.circuit_failure(guard["project"], guard["client"], "UNKNOWN")
        return
    if launched:
        # An actual start happened: fail closed on spend, never release.
        quota.complete(guard["decision"], usage=usage,
                       observed_model=observed_model, session_id=session_id)
        if state in {"FAILED", "REJECTED", "TIMEOUT"}:
            quota.circuit_failure(guard["project"], guard["client"], "DETERMINISTIC")
        return
    quota.abort(guard["decision"], state)
    if state in {"FAILED", "REJECTED"}:
        quota.circuit_failure(guard["project"], guard["client"], "DETERMINISTIC")


def _antigravity_client_flags_ok(entry: dict) -> tuple[bool, list[str]]:
    """C-003: preflight approval is a config gate, not a runtime override.

    A client whose ``enabled`` / ``real_mode`` /
    ``real_preflight_approved`` flag is not explicitly true must never be
    flipped on in memory and sent to a real adapter.
    """
    required = ("enabled", "real_mode", "real_preflight_approved")
    denied = [name for name in required if entry.get(name) is not True]
    return (not denied), denied


def _antigravity_config_denied(entry: dict) -> list[str]:
    """Return config flags that forbid an Antigravity client (C-003)."""
    required = ("enabled", "real_mode", "real_preflight_approved")
    return [name for name in required if entry.get(name, False) is not True]


def _agy_timeout_tree(broker):
    """One bridge per attempt. Read the matching Host outcome before cleanup drops its handle."""
    if len(broker.launches) != 1:
        return None
    launch_id, record = next(iter(broker.launches.items()))
    status = broker.host.status(launch_id)
    launch = status.get("launch") or {}
    outcome = status.get("outcome") or {}
    if (launch.get("launch_id") == launch_id and record.get("broker_fact_sha256")
            and launch.get("fact_sha256") == record["broker_fact_sha256"]
            and outcome.get("timed_out") is True and type(outcome.get("tree_empty")) is bool):
        return outcome["tree_empty"]
    return None


def _run_antigravity_step(project: Path, request: dict) -> dict:
    """Run one native agy.exe attempt with cancellation and session continuation.

    The eight-method adapter lifecycle is reused verbatim; this function only
    adds a project-level stop watcher and a timeout-scaled poll loop because the
    default 15-second poll window is too short for real coding runs.
    """
    context = request.get("antigravity") or {}
    if not context.get("context_ok"):
        message = context.get("reason_detail") or ANTIGRAVITY_NO_CONTEXT
        return {
            "status": "BLOCKED",
            "reason_code": context.get("block_reason_code") or "NO_SESSION_CONTEXT",
            "reason_detail": message, "error": message, "output": message,
            "artifacts": [],
        }
    guard = _antigravity_guard(project, request)
    if guard and guard.get("blocked"):
        return guard["blocked"]
    try:
        integration = _antigravity_integration()
        clients = json.loads((ROOT / "adapters" / "client_integration" / "configs" / "clients.json").read_text(encoding="utf-8"))
        policy = json.loads((ROOT / "adapters" / "client_integration" / "configs" / "personal_local.json").read_text(encoding="utf-8"))
        mode = context.get("mode", "cli")
        client_id = request.get("antigravity_client_id") or "antigravity-cli"
        if client_id not in (clients.get("clients") or {}):
            client_id = "antigravity-cli"
        entry = clients["clients"][client_id]
        if (request.get("execution_tier") != "LOCAL_TRUSTED_OWNER"
                or entry.get("execution_tier") != "LOCAL_TRUSTED_OWNER"):
            _settle_antigravity_guard(guard, "BLOCKED")
            message = "Antigravity requires an explicit matching LOCAL_TRUSTED_OWNER request and profile"
            return {"status": "BLOCKED", "reason_code": "EXECUTION_TIER_REQUIRED",
                    "reason_detail": message, "error": message,
                    "output": message, "artifacts": []}
        # C-003: configuration is a gate, not a set of suggestions.  A false
        # value must block before any adapter or process is created; do NOT
        # overwrite it with True.
        denied_flags = _antigravity_config_denied(entry)
        if denied_flags:
            message = "antigravity client %s denied by config: %s" % (
                client_id, ", ".join(denied_flags))
            _settle_antigravity_guard(guard, "BLOCKED")
            return {"status": "BLOCKED",
                    "reason_code": "CLIENT_CONFIG_DENIED",
                    "reason_detail": message, "error": message,
                    "output": message, "artifacts": []}
        if mode == "cli":
            entry["executable"] = context.get("executable")
            if context.get("sha256_pin"):
                entry["executable_sha256"] = context.get("sha256_pin")
            # Preserve the owner-configured pin; discovery is not authority.
        from agenthub_workers.host_trust import verify_host_trust
        trust = verify_host_trust(provider=client_id)
        if not trust.get("ok"):
            _settle_antigravity_guard(guard, "BLOCKED")
            message = str(trust.get("detail") or "host trust not provisioned")
            return {"status": "BLOCKED",
                    "reason_code": str(trust.get("code") or "HOST_TRUST_NOT_PROVISIONED"),
                    "reason_detail": message, "error": message,
                    "output": message, "artifacts": []}
        state_root = Path(project).resolve() / STATE_NAME / "antigravity"
        from client_integration.broker_bridge import Task27HostBrokerBridge  # type: ignore
        broker = Task27HostBrokerBridge(
            root=Path(project).resolve() / STATE_NAME / "broker" / "local_owner",
            state_root=Path(project).resolve() / STATE_NAME / "workers",
            trust_context=trust)
        adapter = integration.create_antigravity_adapter(client_id, clients, policy, broker, state_root)
        task = _antigravity_task(request, client_id)
        from personal.workers import codex_bridge
        expected_paths = [str(item["path"] if isinstance(item, dict) else item)
                          for item in (task.get("expected_artifacts") or [])]
        artifacts_before = codex_bridge._expected_before(project, expected_paths)
        started = time.time()
        operations: list[dict] = []
        run_result: dict = {
            "schema": "agenthub.antigravity.run-result/2",
            "task_id": task["task_id"], "run_id": task["run_id"],
            "client_id": adapter.client_id, "adapter_id": adapter.adapter_id,
            "operations": operations, "started_epoch": started,
        }

        def record(env):
            operations.append(_brief(env))
            return env

        terminal = None
        doctor = record(adapter.doctor())
        if doctor.get("status") in {"BLOCKED", "REJECTED"}:
            run_result["final_status"] = doctor.get("status")
        else:
            prep = record(adapter.prepare(task))
            if prep.get("status") in {"BLOCKED", "REJECTED"}:
                run_result["final_status"] = prep.get("status")
            else:
                if guard and "decision" in guard:
                    from personal import quota
                    lifecycle = quota.begin_launch(guard["decision"])
                    if not lifecycle.get("ok"):
                        _settle_antigravity_guard(guard, "BLOCKED")
                        msg = "quota.begin_launch refused: %s" % lifecycle.get("code")
                        return {"status": "BLOCKED", "reason_code": str(lifecycle.get("code") or "STATE_UNAVAILABLE"),
                                "reason_detail": msg, "error": msg, "output": msg, "artifacts": []}
                start = record(adapter.start(task))
                if start.get("status") not in {"STARTED", "RUNNING", "RESULT_READY"}:
                    run_result["final_status"] = start.get("status") or "UNCERTAIN"
                else:
                    # Durable launch evidence: the reservation must be settled
                    # as consumed even when a later status is FAILED/CANCELLED.
                    if guard:
                        guard["launched"] = True
                        if "decision" in guard:
                            from personal import quota
                            quota.confirm_started(guard["decision"])
                    terminal = None
                    cancelled = False
                    poll_box: dict = {}

                    poll_deadline = time.monotonic() + max(1, int(request.get("timeout_seconds") or 300))
                    poll_count = 0

                    def _poll_once():
                        nonlocal poll_count
                        try:
                            while time.monotonic() < poll_deadline:
                                envelope = adapter.poll(task)
                                poll_count += 1
                                poll_box["envelope"] = envelope
                                if str(envelope.get("status") or "").upper() not in {"NEW", "STARTED", "RUNNING", "PREPARED"}:
                                    return
                                time.sleep(0.05)
                        except Exception as exc:  # surfaced below, never hidden
                            poll_box["error"] = exc

                    poll_thread = threading.Thread(target=_poll_once, daemon=True)
                    poll_thread.start()
                    while poll_thread.is_alive():
                        if time.monotonic() >= poll_deadline:
                            cancel_env = record(adapter.cancel(task))
                            cancel_st = str((cancel_env or {}).get("status") or "").upper()
                            run_result["tree_empty"] = (cancel_st == "CANCELLED")
                            if cancel_st == "CANCELLED":
                                poll_box["envelope"] = {
                                    "status": "TIMEOUT", "reason_code": "TIMEOUT",
                                    "tree_empty": True,
                                    "reason_detail": "wall-clock timeout elapsed; process tree terminated",
                                }
                            else:
                                poll_box["envelope"] = {
                                    "status": "UNCERTAIN", "reason_code": "TIMEOUT",
                                    "tree_empty": False,
                                    "reason_detail": "wall-clock timeout elapsed; cancel outcome uncertain",
                                }
                            break
                        if _stop_requested(project):
                            append_event(project, {"kind": "ANTIGRAVITY_STOP_WATCH_HIT",
                                                   "step_id": request["step_id"]})
                            try:
                                cancel_reply = record(adapter.cancel(task))
                                cancelled = cancel_reply.get("status") == "CANCELLED"
                            except Exception as exc:
                                # The run may have finished in the same instant.
                                # Do not turn that benign race into a BLOCKED result.
                                append_event(project, {"kind": "ANTIGRAVITY_CANCEL_RACE",
                                                       "step_id": request["step_id"],
                                                       "error": f"{type(exc).__name__}: {exc}"})
                            break
                        poll_thread.join(0.5)
                    poll_thread.join(5.0)
                    if "error" in poll_box:
                        raise poll_box["error"]
                    if "envelope" in poll_box:
                        poll_env = record(poll_box["envelope"])
                        terminal = poll_env
                    if cancelled and terminal is None:
                        terminal = {"status": "CANCELLED", "reason_code": "CANCELLED_BY_HOST"}
                    if (cancelled and terminal is not None
                            and str(terminal.get("status") or "").upper() != "RESULT_READY"):
                        # The Host confirmed the operator cancel.  A killed
                        # process may still emit a CLIENT_ERROR_EVENT; the
                        # business outcome is CANCELLED, not FAILED.
                        terminal = {"status": "CANCELLED", "reason_code": "CANCELLED",
                                    "detail": "operator cancel confirmed by Host broker"}
                    if terminal is None:
                        terminal = record(adapter.reconcile(
                            task, actor="agenthub-task39",
                            note="poll did not return a terminal state; reconcile without replay"))
                    if str(terminal.get("status") or "").upper() in {
                            "UNCERTAIN", "UNKNOWN", "RUNNING", "PREPARED"}:
                        terminal = record(adapter.reconcile(
                            task, actor="agenthub-task39",
                            note="terminal state unresolved; reconcile without replay"))
                    run_result["final_status"] = terminal.get("status")
                    if run_result["final_status"] == "TIMEOUT":
                        observed = _agy_timeout_tree(broker)
                        if observed is not None:
                            run_result["tree_empty"] = observed
                    run_result["poll_count"] = poll_count
                    collected = record(adapter.collect_artifacts(task))
                    if collected.get("status") == "RESULT_READY" and run_result["final_status"] != "RESULT_READY":
                        run_result["final_status"] = "RESULT_READY"
                    run_result["collect_artifacts"] = collected
            record(adapter.cleanup(task))

        run_result["finished_epoch"] = time.time()
        run_result["duration_seconds"] = round(run_result["finished_epoch"] - started, 3)
        run_result["terminal"] = operations[-1] if operations else {}
        try:
            from agenthub_workers.ids import run_dir_name  # type: ignore
            run_root = state_root / "runs" / run_dir_name(task)
            run_root.mkdir(parents=True, exist_ok=True)
            write_json(run_root / "run_result.json", run_result)
        except Exception:
            pass
        result = _antigravity_to_result(run_result, project, state_root, task, mode,
                                        artifacts_before=artifacts_before)
        av = result.get("antigravity_verification") or {}
        req_model = av.get("model_requested") or "UNKNOWN"
        rep_model = av.get("model_observed") or "UNKNOWN"
        result["requested_model"] = req_model
        result["reported_model"] = rep_model
        result["model_id"] = rep_model
        result["model_mismatch"] = (
            rep_model not in ("", "UNKNOWN", "unknown")
            and req_model not in ("", "UNKNOWN", "unknown")
            and rep_model != req_model
        )
        result["usage"] = av.get("usage")
        result["duration_seconds"] = run_result["duration_seconds"]
        result["stdout_sha256"] = (run_result.get("terminal") or {}).get("stdout_sha256")
        result["stderr_sha256"] = (run_result.get("terminal") or {}).get("stderr_sha256")
        tree_empty = (
            run_result["tree_empty"] if "tree_empty" in run_result
            else (terminal or {}).get("tree_empty")
        )
        if tree_empty is None and result.get("status") == "TIMEOUT" and any(
            str(op.get("operation") or "") == "cancel"
            and str(op.get("status") or "").upper() == "CANCELLED"
            for op in (run_result.get("operations") or [])
        ):
            tree_empty = True
        result["tree_empty"] = tree_empty
        result["trust_profile"] = trust.get("trust_profile")
        result["isolation_claim"] = trust.get("isolation_claim")
        result["host_key_id"] = trust.get("host_key_id")
        result["launch_evidence"] = bool(guard and guard.get("launched"))
        result["quota_reservation_id"] = (guard or {}).get("decision", {}).get("reservation_id")
        result["antigravity_run"] = {
            "client_id": adapter.client_id,
            "duration_seconds": run_result["duration_seconds"],
            "operations": operations,
            "session_id": av.get("session_id"),
            "final_status": run_result.get("final_status"),
        }
        append_event(project, {
            "kind": "ANTIGRAVITY_VERIFY",
            "run_id": request.get("run_id"),
            "client_id": adapter.client_id,
            "profile": request.get("routing_profile"),
            "final_status": run_result.get("final_status"),
            "verification": result.get("antigravity_verification"),
        })
        _settle_antigravity_guard(
            guard,
            run_result.get("final_status") or result.get("status"),
            usage=av.get("usage"),
            observed_model=rep_model if rep_model not in ("UNKNOWN", "unknown") else None,
            session_id=av.get("session_id"),
        )
        return result
    except Exception as exc:
        _settle_antigravity_guard(guard, "ERROR")
        message = f"Antigravity 适配执行失败：{type(exc).__name__}: {exc}"
        return {
            "status": "BLOCKED", "reason_code": "ANTIGRAVITY_ADAPTER_ERROR",
            "reason_detail": message, "error": message, "output": message,
            "artifacts": [],
        }


def _token_saver_command_safety():
    """Load Token-Saver's command-safety checker from its pure helper module.

    token-saver.py has a top-level await, so we compile the AST with that final
    assignment removed (the same technique its own tests use).
    """
    import ast

    path = ROOT / "src" / "token_saver" / "token-saver.py"
    if not path.is_file():
        path = ROOT / "token_saver" / "token-saver.py"
    if not path.is_file():
        return None
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    body = [node for node in tree.body
            if not (isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == "final_report"
                            for target in node.targets))]
    namespace: dict = {"__name__": "agenthub_token_saver_helpers",
                       "__file__": str(path)}
    try:
        exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), namespace)
    except Exception:  # noqa: BLE001 - fail closed in the caller
        return None
    checker = namespace.get("check_command_safety")
    return checker if callable(checker) else None


def regress_step(project: Path, step_id: str) -> dict:
    """Run a Local-only regression for an already-existing acceptance command.

    This is the second half of "Codex repairs, Local verifies": it never builds a
    model command and never authors a test.  If no explicit acceptance command
    exists it falls back to the project's existing ``tests`` directory, and
    otherwise reports SKIPPED rather than pretending to have verified anything.
    """
    import shlex
    project = Path(project).resolve()
    try:
        state = load_state(project)
    except FileNotFoundError:
        return {"status": "SKIPPED", "reason_code": "PROJECT_NOT_INITIALIZED"}
    step = next((s for s in state.get("steps") or []
                 if s.get("step_id") == step_id), None)
    if step is None:
        return {"status": "SKIPPED", "reason_code": "STEP_NOT_FOUND"}
    argv: list[str] | None = None
    source = "acceptance_commands"
    for command in (step.get("acceptance_commands") or [])[:3]:
        if isinstance(command, str) and command.strip():
            argv = shlex.split(command, posix=False)
            break
        if isinstance(command, list) and command:
            argv = [str(part) for part in command]
            break
    if argv is None:
        source = "acceptance_criteria"
        for item in step.get("acceptance_criteria") or []:
            text = str(item).strip()
            if text.lower().startswith("cmd:"):
                argv = shlex.split(text.split(":", 1)[1].strip(), posix=False)
                break
            if text.startswith("$ "):
                argv = shlex.split(text[2:].strip(), posix=False)
                break
    if argv is None:
        tests_dir = project / "tests"
        role = str(step.get("role") or "").lower()
        if tests_dir.is_dir() and role in {"test", "tests", "test_run", "tests_run",
                                           "verify", "verify_run"}:
            argv = [sys.executable, "-B", "-X", "utf8", "-m", "unittest",
                    "discover", "-s", "tests", "-v"]
            source = "existing_tests"
    if not argv:
        return {"status": "SKIPPED", "reason_code": "NO_EXISTING_ACCEPTANCE_COMMAND"}
    # C-004: a 12-name blacklist is trivially bypassed by cmd /c, powershell,
    # python -c or a renamed executable.  Reuse Token-Saver's safety checker
    # and add an executable whitelist based on the resolved realpath.
    checker = _token_saver_command_safety()
    if checker is None:
        return {"status": "FAILED", "reason_code": "LOCAL_REGRESSION_CHECKER_UNAVAILABLE",
                "command": argv[:1]}
    safety_reason = checker(shlex.join(argv), True, True)
    resolved = shutil.which(argv[0]) or argv[0]
    real_exe = Path(os.path.realpath(resolved)).name.lower().replace(".exe", "")
    interpreters = {"cmd", "powershell", "pwsh", "sh", "bash", "zsh",
                    "python", "python3", "py", "node", "perl", "ruby", "php",
                    "reg", "regedit", "diskpart", "bcdedit", "takeown", "icacls"}
    is_python = (bool(re.fullmatch(r"python(?:3(?:\.\d+)?)?", real_exe))
                 or real_exe == "py")
    if is_python:
        # Preserve test execution only for Python's explicit unittest module.
        # Any -c/-m other-module invocation is code execution, even when a
        # later argument happens to contain the word "unittest".
        args = [str(part) for part in argv[1:]]
        i = 0
        while i < len(args) and args[i] in {"-B", "-I", "-E", "-s", "-S", "-O", "-OO"}:
            i += 1
        while i < len(args) and args[i] == "-X":
            i += 2
        if real_exe == "py" and i < len(args) and re.fullmatch(r"-3(?:\.\d+)?(?:-32)?", args[i]):
            i += 1
        unittest_only = i + 1 < len(args) and args[i] == "-m" and args[i + 1] == "unittest"
    else:
        unittest_only = False
    if safety_reason or ((real_exe in interpreters or is_python) and not unittest_only):
        return {"status": "FAILED", "reason_code": "LOCAL_REGRESSION_COMMAND_DENIED",
                "reason_detail": safety_reason or "executable not allowed: %s" % real_exe,
                "command": argv[:1]}
    timeout = min(int(step.get("timeout_seconds") or 300), 600)
    started = time.monotonic()
    try:
        completed = subprocess.run(
            argv, cwd=str(project), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            shell=False,  # C-004: never reinterpret argv through a shell
        )
        timed_out = False
    except subprocess.TimeoutExpired:
        completed = None
        timed_out = True
    except OSError as exc:
        completed = None
        timed_out = False
    status = ("FAILED" if timed_out or completed is None
              else ("PASSED" if completed.returncode == 0 else "FAILED"))
    record = {
        "schema": "agenthub.local-regression/1",
        "step_id": step_id,
        "attempt": int(step.get("attempt") or 0),
        "status": status,
        "reason_code": ("LOCAL_REGRESSION_TIMEOUT" if timed_out else
                        "OK" if status == "PASSED" else "LOCAL_REGRESSION_FAILED"),
        "source": source,
        "command": argv,
        "exit_code": None if completed is None else completed.returncode,
        "stdout_sha256": None,
        "stderr_sha256": None,
        "duration_seconds": round(time.monotonic() - started, 3),
        "at": now(),
    }
    if completed is not None:
        record["stdout_sha256"] = hashlib.sha256(
            (completed.stdout or "").encode("utf-8")).hexdigest()
        record["stderr_sha256"] = hashlib.sha256(
            (completed.stderr or "").encode("utf-8")).hexdigest()
        record["stdout_tail"] = (completed.stdout or "")[-1200:]
        record["stderr_tail"] = (completed.stderr or "")[-1200:]
    state_root = project / STATE_NAME / "state" / "regressions"
    state_root.mkdir(parents=True, exist_ok=True)
    try:
        write_json(state_root / ("%s-%02d.json" % (
            step_id, int(step.get("attempt") or 0))), record)
    except OSError:
        pass
    return record


def state_path(project: Path) -> Path:
    return Path(project).resolve() / STATE_NAME / "state.json"


def load_state(project: Path) -> dict:
    path = state_path(project)
    if not path.is_file():
        raise FileNotFoundError(f"Project not initialized: {project}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_state(project: Path, state: dict) -> None:
    state["updated_at"] = now()
    with state_lock(project):
        atomic_write_json(state_path(project), state)


def append_event(project: Path, event: dict) -> None:
    event.setdefault("at", now())
    with state_lock(project):
        path = Path(project).resolve() / STATE_NAME / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")


STEP_SPECS = [
    {"step_id": "STEP-01", "title": "需求分析与测试设计输入", "agent": "local", "role": "requirements",
     "depends_on": [], "artifacts": ["inputs/requirements.json"]},
    {"step_id": "STEP-02", "title": "实现 Python 模块", "agent": None, "role": "implement",
     "depends_on": ["STEP-01"], "artifacts": ["src/calc.py"]},
    {"step_id": "STEP-03", "title": "独立编写单元测试", "agent": None, "role": "tests",
     "depends_on": ["STEP-01"], "artifacts": ["tests/test_calc.py"]},
    {"step_id": "STEP-04", "title": "真实运行测试并汇总", "agent": "local", "role": "verify",
     "depends_on": ["STEP-02", "STEP-03"], "artifacts": ["results/test_results.json", "results/test_stdout.log", "results/test_stderr.log"]},
    {"step_id": "STEP-05", "title": "Reviewer 审查实际产物", "agent": "local", "role": "review",
     "depends_on": ["STEP-04"], "artifacts": ["results/review.json", "results/review_evidence.json"]},
    {"step_id": "STEP-06", "title": "汇总最终交付物", "agent": "local", "role": "summarize",
     "depends_on": ["STEP-05"], "artifacts": ["results/FINAL_DELIVERY.md"]},
]


def _new_steps(agents: list[str]) -> list[dict]:
    steps = []
    for i, spec in enumerate(STEP_SPECS):
        agent = spec["agent"] if spec["agent"] else (agents[i % len(agents)] if agents else "local")
        steps.append({
            "step_id": spec["step_id"],
            "title": spec["title"],
            "agent": agent,
            "role": spec["role"],
            "depends_on": list(spec["depends_on"]),
            "expected_artifacts": list(spec["artifacts"]),
            "artifacts": [],
            "status": "PENDING",
            "attempt": 0,
            "run_id": "",
            "reason_code": "",
            "error": "",
            "started_at": "",
            "finished_at": "",
        })
    return steps


def _write_contract(project: Path, goal: str) -> None:
    """Store the single shared contract; parallel steps read this, not history."""
    path = Path(project) / "inputs" / "contract.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (
        "# 项目接口契约\n\n"
        "以下为所有并行步骤共享的最小契约；执行者只读取本文件与本人任务所需输入，"
        "不要读取其他步骤历史或事件日志。\n\n"
        f"{goal.strip()}\n"
    )
    path.write_text(body, encoding="utf-8")


def project_init(project: Path, goal: str) -> dict:
    project = Path(project).resolve()
    path = state_path(project)
    if path.is_file():
        raise ValueError("Project already initialized; refusing to overwrite existing state")
    project.mkdir(parents=True, exist_ok=True)
    for sub in ("inputs", "src", "tests", "results", STATE_NAME, "runs"):
        (project / sub).mkdir(parents=True, exist_ok=True)
    (project / "inputs" / "goal.md").write_text(goal.strip() + "\n", encoding="utf-8")
    _write_contract(project, goal)
    state = {
        "schema": SCHEMA,
        "mode": MODE,
        "project": str(project),
        "goal": goal.strip(),
        "created_at": now(),
        "updated_at": now(),
        "config": {"agents": ["local"], "parallel": 1, "timeout_seconds": 120, "launch_budget": 8},
        "budget": {"reserved": 0, "used": 0, "max": 8},
        "control": {"paused": False, "stop_requested": False},
        "steps": _new_steps(["local"]),
        "review": {"status": "PENDING", "local_conclusion": "", "independent_conclusion": "", "evidence": ""},
    }
    save_state(project, state)
    append_event(project, {"kind": "PROJECT_INIT", "goal": goal.strip()})
    return {"status": "INITIALIZED", "project": str(project), "state": str(path)}


def plan_configure(project: Path, agents: list[str] | None, parallel: int | None,
                   timeout: int | None, budget: int | None) -> dict:
    from personal import authorization

    state = load_state(project)
    for agent in (agents or []):
        auth = authorization.decide(client=str(agent), entrypoint="cli",
                                    allow_deferred_model=True)
        if not auth["allowed"]:
            raise PermissionError("%s: %s" % (auth["code"], auth["reason"]))
    running = {s["step_id"] for s in state["steps"] if s["status"] in ("RUNNING", "COMPLETED")}
    if running:
        raise ValueError("Cannot reconfigure a running/completed plan; create a new project")
    cfg = state["config"]
    if agents:
        cfg["agents"] = [a.strip() for a in agents if a.strip()]
    if parallel is not None:
        if not 1 <= parallel <= 4:
            raise ValueError("parallel must be between 1 and 4")
        cfg["parallel"] = parallel
    if timeout is not None:
        if timeout < 5:
            raise ValueError("timeout_seconds must be >= 5")
        cfg["timeout_seconds"] = timeout
    if budget is not None:
        if budget < 1:
            raise ValueError("launch_budget must be >= 1")
        cfg["launch_budget"] = budget
        state["budget"]["max"] = budget
    state["steps"] = _new_steps(cfg["agents"])
    save_state(project, state)
    append_event(project, {"kind": "PLAN_CONFIGURED", "config": cfg})
    return {"status": "PLANNED", "config": cfg, "steps": [s["step_id"] for s in state["steps"]]}


def _safe_rel_path(value: str) -> bool:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return False
    parts = Path(value).parts
    return not any(part in {"..", ""} for part in parts) and not value.startswith("/")


def build_steps(specs: list[dict], goal: str = "", *,
                entrypoint: str = "workflow", project=None) -> list[dict]:
    """Normalize a user-defined DAG; fill agent/model via the routing policy.

    This is the lower-layer choke point: direct callers cannot bypass the
    single authorization policy by skipping CLI/Controller/MCP/Panel.
    """
    from personal import authorization, routing
    steps: list[dict] = []
    seen: set[str] = set()
    for index, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise ValueError("each step must be an object")
        step_id = str(spec.get("step_id") or f"STEP-{index + 1:02d}").strip()
        if not step_id or step_id in seen:
            raise ValueError(f"duplicate or empty step_id: {step_id}")
        seen.add(step_id)
        role = str(spec.get("role") or "implement").strip()
        title = str(spec.get("title") or step_id).strip()
        base = {"step_id": step_id, "title": title, "role": role,
                "task_type": spec.get("task_type"), "agent": spec.get("agent"),
                "model": spec.get("model"), "routing_profile": spec.get("routing_profile")}
        rec = routing.recommend(base, goal)
        agent = str(spec.get("agent") or "").strip() or rec["agent"]
        if agent == "auto":
            agent = rec["agent"]
        model = spec.get("model") or (rec.get("model") if agent == "antigravity" else None)
        profile = spec.get("routing_profile") or (rec.get("routing_profile") if agent == "antigravity" else None)
        auth = authorization.decide(
            client=agent, model=model or None, role=role, entrypoint=entrypoint,
            reasoning_effort=str(spec.get("reasoning_effort") or "") or None,
            allow_deferred_model=True, project=project)
        if not auth["allowed"]:
            raise PermissionError("%s: %s" % (auth["code"], auth["reason"]))
        artifacts = spec.get("expected_artifacts") or spec.get("artifacts") or []
        if not isinstance(artifacts, list) or not artifacts or not all(_safe_rel_path(a) for a in artifacts):
            raise ValueError(f"{step_id}: expected_artifacts must be non-empty relative POSIX paths")
        depends = spec.get("depends_on") or []
        if not isinstance(depends, list) or any(not isinstance(d, str) for d in depends):
            raise ValueError(f"{step_id}: depends_on must be a list of step ids")
        steps.append({
            "step_id": step_id, "title": title, "agent": agent, "role": role,
            "task_type": spec.get("task_type"),
            "model": model or "",
            "reasoning_effort": spec.get("reasoning_effort") or "",
            "routing_profile": profile or "",
            "session_from": spec.get("session_from") or "",
            "custom_prompt": str(spec.get("prompt") or ""),
            "depends_on": depends,
            "expected_artifacts": list(artifacts),
            # 规划器契约：预算/超时/输入/验收条件原样带进状态，不被调度层丢弃。
            "budget": spec.get("budget") or {},
            "timeout_seconds": int(spec["timeout_seconds"]) if spec.get("timeout_seconds") else 0,
            "inputs": list(spec.get("inputs") or []),
            "acceptance_criteria": list(spec.get("acceptance_criteria") or []),
            "artifacts": [], "status": "PENDING", "attempt": 0,
            "run_id": "", "reason_code": "", "error": "",
            "started_at": "", "finished_at": "", "attempt_history": [],
        })
    known = {s["step_id"] for s in steps}
    for step in steps:
        for dep in step["depends_on"]:
            if dep not in known:
                raise ValueError(f"{step['step_id']}: unknown dependency {dep}")
            if dep == step["step_id"]:
                raise ValueError(f"{step['step_id']}: self dependency")
    # Cycle detection (Kahn).
    indeg = {s["step_id"]: 0 for s in steps}
    for s in steps:
        for _ in s["depends_on"]:
            indeg[s["step_id"]] += 1
    queue = [sid for sid, n in indeg.items() if n == 0]
    visited = 0
    while queue:
        sid = queue.pop()
        visited += 1
        for s in steps:
            if sid in s["depends_on"]:
                indeg[s["step_id"]] -= 1
                if indeg[s["step_id"]] == 0:
                    queue.append(s["step_id"])
    if visited != len(steps):
        raise ValueError("dependency cycle detected")
    return steps


def configure_steps(project: Path, specs: list[dict], goal: str | None = None, *,
                    entrypoint: str = "workflow") -> dict:
    """Replace the task DAG with a user-defined one (no running steps allowed)."""
    state = load_state(project)
    if any(s["status"] == "RUNNING" for s in state["steps"]):
        raise ValueError("Cannot replace a running plan; stop the run first")
    if goal:
        state["goal"] = goal.strip()
        (Path(project) / "inputs" / "goal.md").write_text(goal.strip() + "\n", encoding="utf-8")
        _write_contract(project, goal)
    steps = build_steps(specs, state.get("goal", ""), entrypoint=entrypoint,
                        project=project)
    state["steps"] = steps
    state["config"]["agents"] = sorted({s["agent"] for s in steps})
    state["control"] = {"paused": False, "stop_requested": False}
    state["review"] = {"status": "PENDING", "local_conclusion": "", "independent_conclusion": "", "evidence": ""}
    state["budget"]["reserved"] = 0
    save_state(project, state)
    append_event(project, {"kind": "PLAN_STEPS_CONFIGURED",
                           "steps": [s["step_id"] for s in steps]})
    return {"status": "CONFIGURED", "steps": [s["step_id"] for s in steps],
            "agents": state["config"]["agents"]}


def repair_step(project: Path, step_id: str, *, prompt: str | None = None,
                agent: str | None = None, model: str | None = None,
                note: str = "") -> dict:
    """Explicitly repair a failed step and open a new attempt (never auto-replay)."""
    state = load_state(project)
    step = next((s for s in state["steps"] if s["step_id"] == step_id), None)
    if step is None:
        raise ValueError(f"Unknown step: {step_id}")
    allowed = {"FAILED", "BLOCKED", "CANCELLED", "BLOCKED_BY_DEP"}
    if step["status"] not in allowed:
        if step["status"] == "UNCERTAIN":
            raise PermissionError(
                "UNCERTAIN steps require explicit quota and launch reconciliation before repair")
        raise ValueError(f"Only failed/blocked steps can be repaired, got {step['status']}")
    history = list(step.get("attempt_history") or [])
    history.append({
        "attempt": step.get("attempt"), "status": step.get("status"),
        "reason_code": step.get("reason_code"), "run_id": step.get("run_id"),
        "error": step.get("error"), "artifacts": step.get("artifacts"),
        "metrics": step.get("metrics"), "at": now(),
    })
    step["attempt_history"] = history
    step["status"] = "PENDING"
    step["reason_code"] = "EXPLICIT_REPAIR"
    step["error"] = ""
    step["artifacts"] = []
    step["run_id"] = ""
    step["started_at"] = ""
    step["finished_at"] = ""
    step["metrics"] = {}
    if prompt is not None:
        step["custom_prompt"] = str(prompt)
    if agent:
        step["agent"] = str(agent)
    if model is not None:
        step["model"] = str(model)
    if agent == "antigravity" and not step.get("routing_profile"):
        step["routing_profile"] = _antigravity_profile_for(step)
    save_state(project, state)
    append_event(project, {"kind": "STEP_REPAIR", "step_id": step_id,
                           "attempt": step["attempt"], "note": note,
                           "agent": step["agent"], "model": step.get("model", "")})
    return {"status": "REPAIRED", "step_id": step_id, "next_attempt": step["attempt"] + 1,
            "history_count": len(history)}


def record_handoff(project: Path, step_id: str | None, actor: str, note: str) -> dict:
    state = load_state(project)
    if not actor.strip() or not note.strip():
        raise ValueError("actor and note are required")
    entry = {"at": now(), "actor": actor.strip(), "note": note.strip(),
             "step_id": step_id or "", "kind": "人工交接"}
    state.setdefault("handoffs", []).append(entry)
    save_state(project, state)
    append_event(project, {"kind": "MANUAL_HANDOFF", **entry})
    return {"status": "RECORDED", "handoff": entry}


def _prompt_for(step: dict, project: Path) -> str:
    state = load_state(project)
    goal = state.get("goal", "")
    contract_path = Path(project) / "inputs" / "contract.md"
    contract = ""
    if contract_path.is_file():
        # 契约是原始任务契约，不能被历史压缩截断；这里保留前 2400 字并在
        # 下方单独再列一次本步骤的验收条件，避免“压缩后丢掉验收要求”。
        contract = contract_path.read_text(encoding="utf-8").strip()[:2400]
    prompt = (
        f"AgentHub PERSONAL_LOCAL 任务 {step['step_id']}：{step['title']}\n"
        f"总体目标：{goal}\n"
    )
    if contract:
        prompt += (
            "接口契约（只读本契约与本人任务所需输入，不要读取其他步骤历史或事件日志）：\n"
            f"{contract}\n"
        )
    acceptance = [str(a) for a in (step.get("acceptance_criteria") or []) if str(a).strip()]
    if acceptance:
        prompt += (
            "本步骤验收条件（来自原始任务契约，压缩历史不得省略，必须逐条满足）：\n"
            + "\n".join("- " + a for a in acceptance) + "\n"
        )
    inputs = [str(i) for i in (step.get("inputs") or []) if str(i).strip()]
    if inputs:
        prompt += "本步骤输入：%s\n" % ", ".join(inputs)
    try:
        from personal.v14 import memory as memory_mod  # 延迟导入，避免循环
        block = memory_mod.context_block(project, query="%s %s" % (step["step_id"], step["title"]))
        if block:
            prompt += block + "\n"
    except Exception:  # noqa: BLE001 - 记忆不可用不影响任务下发
        pass
    if step.get("custom_prompt"):
        prompt += "本步骤补充要求：" + str(step["custom_prompt"]).strip() + "\n"
    if step.get("agent") == "antigravity":
        prompt += (
            "执行约束：你在本任务专属的当前工作目录中工作；请直接在当前目录创建以下相对路径文件："
            f"{', '.join(step['expected_artifacts'])}。不要写绝对路径，不要修改项目目录之外的文件。\n"
            "本机策略只自动接受文件编辑，不接受 shell/终端命令：不要运行 python、pip、pytest 或任何命令，"
            "直接用写文件工具产出内容；编译、执行与测试由后续 Local 步骤完成。"
            "即使命令被拒绝也不要中止，继续写文件。\n"
            "只使用读文件/列目录/写文件三类工具；不要调用 MCP、工作流、子代理、浏览器、任务管理或任何网络工具，"
            "也不要询问权限或等待确认。写完声明产物后立即结束，不要重复验证。\n"
        )
    else:
        prompt += f"请在目录 {project} 中生成并保存产物：{', '.join(step['expected_artifacts'])}。\n"
    prompt += "只使用合成/非敏感内容；不要访问网络、凭据或系统配置；不要修改其他项目。"
    # V1.1: a real client (e.g. Doubao CLI) executing STEP-02 must know the
    # exact contract that the following local test step verifies.  The local
    # worker ignores the prompt and writes the same contract directly, so this
    # addition only constrains real model clients and keeps local behavior.
    if step["step_id"] == "STEP-02" and "src/calc.py" in (step.get("expected_artifacts") or []):
        prompt += (
            "\n产物 src/calc.py 必须是一个可被 Python 导入的模块，且提供以下函数："
            "add(a,b) 返回 a+b；sub(a,b) 返回 a-b；mul(a,b) 返回 a*b；"
            "div(a,b) 返回 a/b，b=0 时抛出 ZeroDivisionError；"
            "clamp(value,low,high) 返回 max(low,min(value,high))，low>high 时抛出 ValueError。"
            "只写这一个文件，不要写测试或其他文件。"
        )
    return prompt


def _safe_leader_id(project: Path) -> str:
    """把项目目录名转成 Broker 认可的 ASCII 协调标识。

    中文项目名（V1.4 对话式入口会自动生成中文目录名）不符合
    ``^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$``，直接拼进 leader_task_id 会被
    IdentityError 拒绝，导致所有步骤在 6ms 内 UNCERTAIN。
    这里保留可读前缀，并用路径哈希保证跨项目唯一。
    """
    import hashlib
    import re as _re
    raw = project.name
    slug = _re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-._")[:48]
    digest = hashlib.sha1(str(project.resolve()).encode("utf-8")).hexdigest()[:8]
    if not slug or not _re.match(r"[A-Za-z0-9]", slug):
        slug = "proj"
    return "PERSONAL-%s-%s" % (slug, digest)


def _request_for(project: Path, step: dict) -> dict:
    state = load_state(project)
    import uuid
    # Globally unique per launch: re-planning a project must never collide with
    # a previous attempt in the Broker's durable run table and become an
    # IDEMPOTENT_REPLAY that skips process start.
    launch_nonce = uuid.uuid4().hex[:8]
    run_id = f"RUN-{step['step_id']}-{step['attempt']:02d}-{launch_nonce}"
    # The Host Broker resolves relative expected_artifacts against `cwd`, and
    # local_worker writes them against `--project`.  Both must share one root,
    # otherwise a real artifact is reported ARTIFACT_MISSING.  PERSONAL_LOCAL
    # deliberately does not claim OS-level directory isolation: per-attempt
    # isolation is provided by the Broker's evidence directory and by the
    # per-attempt prompt under runs/<step_id>/.
    workdir = project.resolve()
    (project / STATE_NAME / "work" / step["step_id"]).mkdir(parents=True, exist_ok=True)
    (project / "runs" / step["step_id"]).mkdir(parents=True, exist_ok=True)
    prompt_path = project / "runs" / step["step_id"] / f"prompt-{step['attempt']:02d}.txt"
    prompt = _prompt_for(step, project)
    prompt_path.write_text(prompt, encoding="utf-8")
    agent = step["agent"]
    profile = None
    model = step.get("model") or None
    session_id = None
    if not agent or agent == "auto":
        rec = None
        try:
            from personal import routing
            rec = routing.recommend(step, state.get("goal", ""), project=project)
        except Exception:
            rec = None
        # A router decision that blocked automatic routing must stop here: the
        # old except-and-use-Local fallback would silently turn a paid/unknown
        # refusal into a different execution path.
        if rec is not None and rec.get("routing_blocked"):
            raise RuntimeError(
                "model_router refused automatic routing: %s (%s)"
                % (rec.get("router_code") or "UNKNOWN",
                   "; ".join(rec.get("model_router", {}).get("reasons") or [])))
        if rec is None:
            agent = "local"
        else:
            agent = rec["agent"]
            profile = rec.get("routing_profile")
            model = model or rec.get("model")
    antigravity_context = None
    codex_handoff = None
    worker_prompt = prompt
    if agent == "codex":
        # Codex has no argv built here: the TASK46 adapter owns the command.
        # Give it the compact handoff, never the full project history.
        command = None
        try:
            from personal.controller.handoff_contract import build_worker_handoff
            codex_handoff = build_worker_handoff(project, step)
            worker_prompt = str(codex_handoff.get("compact_summary") or prompt)
        except Exception as exc:  # noqa: BLE001 - a handoff failure must not fake a launch
            codex_handoff = None
            worker_prompt = prompt
            step["handoff_error"] = "%s: %s" % (type(exc).__name__, exc)
    elif agent == "local":
        command = [sys.executable, "-B", "-X", "utf8", str(PERSONAL / "agents" / "local_worker.py"),
                   "--role", step["role"], "--project", str(project.resolve())]
    elif agent == "antigravity":
        # Native agy.exe has a real argv but the eight-method adapter builds it
        # after policy/model resolution, so no command is built here.
        antigravity_context = _antigravity_context()
        command = None
        profile = profile or step.get("routing_profile") or _antigravity_profile_for(step)
        if step.get("session_from"):
            source = next((s for s in state.get("steps", [])
                           if s.get("step_id") == step["session_from"]), None)
            if source:
                session_id = source.get("antigravity_session_id")
    elif _is_l01_agent(project, agent):
        # L01 owns argv and lifecycle; the symbol below is never executed by
        # the controller, it only keeps the request shape stable.
        command = ["L01_BRIDGE"]
    else:
        registry = _clients()
        command = None
        if registry is not None:
            try:
                command = registry.build_command(
                    agent, prompt, str(workdir),
                    model=str(step.get("model") or ""),
                    effort=str(step.get("reasoning_effort") or ""))
            except Exception as exc:
                step["error"] = f"client registry error: {exc}"
        if not command:
            raise RuntimeError(f"Agent {agent} is BLOCKED for real execution: {step.get('error') or 'no official non-interactive interface'}")
    request = {
        "leader_task_id": _safe_leader_id(project),
        "plan_id": "P-PERSONAL-01",
        "step_id": step["step_id"],
        "run_id": run_id,
        "attempt_id": f"ATT-{step['step_id']}-{step['attempt']:02d}-{launch_nonce}",
        "task_id": f"P-PERSONAL-01.{step['step_id']}",
        "client_id": agent,
        "agent": agent,
        "role": step["role"],
        "command": command,
        "cwd": str(workdir),
        "timeout_seconds": int(step.get("timeout_seconds") or state["config"]["timeout_seconds"]),
        "expected_artifacts": list(step["expected_artifacts"]),
        "prompt": worker_prompt if agent == "codex" else prompt,
        "project": str(project.resolve()),
        "routing_profile": profile,
        "model": model,
        "reasoning_effort": step.get("reasoning_effort") or None,
        "session_id": session_id,
    }
    if agent == "codex":
        request["entrypoint"] = "controller"
        request["inputs"] = [str(ref.get("path")) for ref in
                             ((codex_handoff or {}).get("file_refs") or [])
                             if isinstance(ref, dict) and ref.get("path")]
        request["task41_handoff"] = codex_handoff
        request["client_id"] = "codex"
    if agent == "antigravity":
        if (antigravity_context or {}).get("mode") == "session":
            model_text = str(model or "").lower()
            request["antigravity_client_id"] = (
                "antigravity-local-claude" if "claude" in model_text else "antigravity-local")
        else:
            request["antigravity_client_id"] = _antigravity_client_for(profile or "fast_implementation")
        # Persist the launch intent before adapter.prepare()/CreateConversation.
        # This file is written for every attempt, including blocked ones, so an
        # ambiguous response can later be reconciled without a second launch.
        intent = {
            "schema": "agenthub.antigravity.launch-intent/1",
            "task_id": request["task_id"],
            "run_id": request["run_id"],
            "attempt_id": request["attempt_id"],
            "step_id": request["step_id"],
            "prompt_sha256": sha256_file(prompt_path),
            "expected_artifacts": list(step["expected_artifacts"]),
            "agent": agent,
            "client_id": request.get("antigravity_client_id"),
            "mode": (antigravity_context or {}).get("mode"),
            "routing_profile": request.get("routing_profile"),
            "model": request.get("model"),
            "session_id": request.get("session_id"),
            "context_ok": bool(antigravity_context and antigravity_context["context_ok"]),
            "reason_code": (antigravity_context or {}).get("block_reason_code"),
        }
        intent_path = project / STATE_NAME / "antigravity" / "intents" / f"{request['attempt_id']}.json"
        write_json(intent_path, intent)
        request["antigravity"] = antigravity_context
    return request


def _apply_result(project: Path, step: dict, result: dict, reserved: bool) -> None:
    status_map = {"RESULT_READY": "COMPLETED", "REJECTED": "FAILED", "UNCERTAIN": "UNCERTAIN",
                  "CANCELLED": "CANCELLED", "BLOCKED": "BLOCKED"}
    with _LOCK:
        state = load_state(project)
        target = next((s for s in state["steps"] if s["step_id"] == step["step_id"]), None)
        if target is None:
            return
        final_status = status_map.get(result.get("status"), "FAILED")
        launched = bool(result.get("launch_fact") or result.get("launch_started")
                        or result.get("launch_evidence"))
        if reserved:
            if final_status == "UNCERTAIN":
                # No guessing: a possible in-flight model call keeps its
                # reservation until explicit human reconciliation.
                pass
            else:
                state["budget"]["reserved"] = max(0, state["budget"]["reserved"] - 1)
                if launched:
                    # A real launch happened; FAILED/REJECTED/CANCELLED after
                    # start still consumed a model call.  Fail closed on spend.
                    state["budget"]["used"] += 1
        target["status"] = final_status
        if result.get("quota_reservation_id") is not None:
            target["quota_reservation_id"] = result["quota_reservation_id"]
        target["reason_code"] = result.get("reason_code", "")
        target["error"] = str(result.get("error") or result.get("detail") or "")
        target["finished_at"] = now()
        target["run_id"] = step.get("run_id", "")
        artifacts = []
        for item in result.get("artifacts", []):
            rel = item.get("path", "")
            path = (project / rel).resolve()
            if path.is_file() and path.is_relative_to(project.resolve()):
                artifacts.append({"path": rel, "sha256": item.get("sha256") or sha256_file(path),
                                  "bytes": path.stat().st_size})
            else:
                artifacts.append({"path": rel, "sha256": None, "bytes": 0, "missing": True})
        if result.get("session_id"):
            target["client_session_id"] = result["session_id"]
            target["client_transport"] = result.get("transport")
        target["artifacts"] = artifacts
        # Independent fail-closed check: a bridge claiming RESULT_READY without
        # every declared artifact is never allowed to become COMPLETED.
        expected = set(step.get("expected_artifacts", []))
        collected = {a["path"] for a in artifacts if not a.get("missing")}
        if target["status"] == "COMPLETED" and expected - collected:
            target["status"] = "FAILED"
            target["reason_code"] = "ARTIFACT_MISSING"
            target["error"] = "missing declared artifacts: " + ", ".join(sorted(expected - collected))
        target["stdout_sha256"] = result.get("stdout_sha256", "")
        target["stderr_sha256"] = result.get("stderr_sha256", "")
        target["launch_fact_sha256"] = (result.get("launch_fact") or {}).get("sha256", "")
        target["outcome_fact_sha256"] = (result.get("outcome_fact") or {}).get("sha256", "")
        verification = result.get("antigravity_verification") or {}
        if verification:
            target["antigravity_verification"] = verification
            target["antigravity_session_id"] = verification.get("session_id") or verification.get("conversation_id")
            target["model_requested"] = verification.get("model_requested") or "UNKNOWN"
            target["model_observed"] = verification.get("model_observed") or "UNKNOWN"
            target["tokens"] = verification.get("usage") or "UNKNOWN"
        rerun = result.get("antigravity_run") or {}
        if rerun:
            target["agent_run"] = rerun
        try:
            from personal import telemetry
            target["metrics"] = telemetry.step_metrics(
                {**target, "agent": step["agent"]}, result,
                started_at=target.get("started_at"), finished_at=target.get("finished_at"))
        except Exception:
            target["metrics"] = {"status": "UNKNOWN", "note": "telemetry unavailable"}
        if target["status"] == "COMPLETED" and any(a.get("missing") for a in artifacts):
            target["status"] = "FAILED"
            target["reason_code"] = "ARTIFACT_MISSING"
        if step["step_id"] == "STEP-05":
            evidence = project / "results" / "review.json"
            if evidence.is_file():
                review_doc = json.loads(evidence.read_text(encoding="utf-8"))
                state["review"]["local_conclusion"] = review_doc.get("review", {}).get("conclusion", "")
        # V1.4：只有计划里真的存在 review 步骤时才进入审查门；
        # 纯审计类计划（导入外部工程、只做清点）可以显式 NOT_REQUIRED。
        if step["step_id"] == "STEP-04" and target["status"] == "COMPLETED":
            if any(s.get("role") == "review" for s in state.get("steps", [])):
                state["review"]["status"] = "REVIEW_REQUIRED"
        save_state(project, state)
        append_event(project, {"kind": "STEP_FINISHED", "step_id": step["step_id"],
                               "status": target["status"], "reason_code": target["reason_code"],
                               "run_id": target["run_id"], "artifacts": artifacts})
        if target["status"] == "UNCERTAIN":
            append_event(project, {"kind": "UNCERTAIN_NO_AUTO_REPLAY", "step_id": step["step_id"]})



_apply_result_unlocked = _apply_result


def _apply_result(project: Path, step: dict, result: dict, reserved: bool) -> None:
    # v0.3.0 lock order is always core._LOCK -> state_lock (see N04.1); the
    # earlier definition below re-enters _LOCK, which RLock allows.
    with _LOCK:
        with state_lock(project):
            return _apply_result_unlocked(project, step, result, reserved)


def dispatch(project: Path) -> dict:
    """Execute the DAG through the Host Launch Broker. No synthetic scheduler."""
    project = Path(project).resolve()
    state = load_state(project)
    if state["mode"] != MODE:
        raise ValueError(f"Unsupported mode: {state['mode']}")
    # C-006: surface stale durable reservations on every run without changing
    # them.  UNCERTAIN reservations stay until an explicit human reconciliation.
    try:
        from personal import quota

        stale_report = quota.reconcile_stale(project, release=False)
    except Exception as exc:  # noqa: BLE001 - diagnostics only
        stale_report = {"release": False, "stale": 0,
                        "error": "%s: %s" % (type(exc).__name__, exc)}
    bridge = _bridge()
    cancel_active = getattr(bridge, "cancel_active", None)
    max_parallel = int(state["config"]["parallel"])
    completed = {s["step_id"] for s in state["steps"] if s["status"] == "COMPLETED"}
    started = 0

    while True:
        with _LOCK:
            state = load_state(project)
            if state["control"]["stop_requested"]:
                for s in state["steps"]:
                    if s["status"] in ("PENDING", "RUNNING"):
                        s["status"] = "CANCELLED"
                        s["reason_code"] = "STOP_REQUESTED"
                save_state(project, state)
                append_event(project, {"kind": "RUN_STOPPED"})
                break
            if state["control"]["paused"]:
                append_event(project, {"kind": "RUN_PAUSED"})
                break
            # A previously blocked-by-dependency step is eligible again once all
            # of its dependencies have completed.  This does not replay a
            # failed step; it only re-evaluates dependency gating after a
            # successful repair of an upstream dependency.
            reopened = []
            for s in state["steps"]:
                if s["status"] == "BLOCKED_BY_DEP" and all(
                        dep in completed for dep in s["depends_on"]):
                    s["status"] = "PENDING"
                    s["reason_code"] = ""
                    s["error"] = ""
                    reopened.append(s["step_id"])
            if reopened:
                save_state(project, state)
                append_event(project, {"kind": "DEPENDENCY_GATE_REOPENED", "steps": reopened})
            ready = [s for s in state["steps"]
                     if s["status"] == "PENDING" and all(dep in completed for dep in s["depends_on"])]
            if not ready:
                blocked = [s["step_id"] for s in state["steps"] if s["status"] == "PENDING"]
                if blocked:
                    for s in state["steps"]:
                        if s["step_id"] in blocked:
                            s["status"] = "BLOCKED_BY_DEP"
                            s["reason_code"] = "DEPENDENCY_NOT_SATISFIED"
                    save_state(project, state)
                    append_event(project, {"kind": "DEPENDENCY_BLOCKED", "steps": blocked})
                break

            batch = []
            for step in ready[:max_parallel]:
                if state["budget"]["used"] + state["budget"]["reserved"] >= state["budget"]["max"]:
                    step["status"] = "BLOCKED"
                    step["reason_code"] = "LAUNCH_BUDGET_EXHAUSTED"
                    append_event(project, {"kind": "BUDGET_EXHAUSTED", "step_id": step["step_id"]})
                    continue
                step["attempt"] += 1
                step["status"] = "RUNNING"
                step["started_at"] = now()
                step["error"] = ""
                state["budget"]["reserved"] += 1
                batch.append(dict(step))
            save_state(project, state)

        if not batch:
            continue

        def _run_one(step):
            nonlocal started
            try:
                request = _request_for(project, step)
                with _LOCK:
                    cur = load_state(project)
                    target = next(s for s in cur["steps"] if s["step_id"] == step["step_id"])
                    target["run_id"] = request["run_id"]
                    target["status"] = "RUNNING"
                    save_state(project, cur)
                append_event(project, {"kind": "STEP_LAUNCH", "step_id": step["step_id"],
                                       "run_id": request["run_id"], "agent": step["agent"],
                                       "command": request["command"]})
                if step["agent"] == "antigravity":
                    result = _run_antigravity_step(project, request)
                elif _is_l01_agent(project, step["agent"]):
                    from l01.bridge import execute_step as l01_execute_step
                    result = l01_execute_step(request)
                else:
                    # local / doubao / opencode keep the exact V1.1 path.
                    result = bridge.execute_step(request)
                if not isinstance(result, dict):
                    result = {"status": "UNCERTAIN", "reason_code": "INVALID_BRIDGE_RESULT"}
            except Exception as exc:
                result = {"status": "BLOCKED", "reason_code": "BRIDGE_ERROR", "error": str(exc)}
            step["run_id"] = request.get("run_id", "") if "request" in locals() else ""
            started += 1
            _apply_result(project, step, result, reserved=True)
            return step["step_id"], result.get("status")

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_parallel) as pool:
            futures = [pool.submit(_run_one, step) for step in batch]
            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except Exception as exc:
                    append_event(project, {"kind": "WORKER_THREAD_ERROR", "error": str(exc)})
        # refresh completed set from durable state
        state = load_state(project)
        completed = {s["step_id"] for s in state["steps"] if s["status"] == "COMPLETED"}

    state = load_state(project)
    counts = {}
    for s in state["steps"]:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    if counts.get("COMPLETED") == len(state["steps"]):
        status = "COMPLETED" if state.get("review", {}).get("status") in {"ACCEPTED", "REJECTED", "NOT_REQUIRED"} else "COMPLETED_REVIEW_REQUIRED"
    else:
        status = "PARTIAL"
    outcome = {
        "status": status,
        "mode": MODE,
        "step_counts": counts,
        "budget": state["budget"],
        "review": state["review"],
        "launched_this_call": started,
        "stale_reservations": int(stale_report.get("stale") or 0),
    }
    if cancel_active is not None and state["control"]["stop_requested"]:
        outcome["cancel_api"] = "available"
    append_event(project, {"kind": "RUN_SUMMARY", "outcome": outcome})
    return outcome


def set_control(project: Path, action: str) -> dict:
    state = load_state(project)
    if action not in ("pause", "resume", "stop"):
        raise ValueError("action must be pause|resume|stop")
    state["control"]["paused"] = action == "pause"
    state["control"]["stop_requested"] = action == "stop"
    save_state(project, state)
    append_event(project, {"kind": "CONTROL", "action": action})
    result = {"status": "CONTROL_APPLIED", "action": action, "control": state["control"]}
    if action == "stop":
        try:
            bridge = _bridge()
            cancel_active = getattr(bridge, "cancel_active", None)
            if cancel_active is not None:
                running = [s["run_id"] for s in state["steps"] if s["status"] == "RUNNING" and s["run_id"]]
                result["cancel_results"] = [cancel_active(run_id) for run_id in running]
            else:
                result["cancel_results"] = "NOT_SUPPORTED_BY_BRIDGE"
        except Exception as exc:
            result["cancel_results"] = f"ERROR: {exc}"
    return result


def reconcile_manual(project: Path, step_id: str, by: str, reason: str,
                     *, launch_evidence: bool | None = None) -> dict:
    """Explicit human reconciliation of an UNCERTAIN step.

    The operator must explicitly state whether a launch actually happened.
    The durable reservation is settled with the operator's reason as evidence;
    a failed settlement leaves the business step UNCERTAIN and unreplayable.
    """
    state = load_state(project)
    step = next((s for s in state["steps"] if s["step_id"] == step_id), None)
    if step is None:
        raise ValueError(f"Unknown step: {step_id}")
    if step["status"] != "UNCERTAIN":
        raise ValueError("Only UNCERTAIN steps can be reconciled manually")
    if not by.strip() or not reason.strip():
        raise ValueError("by and reason are required")
    reservation_id = step.get("quota_reservation_id")
    settlement = {"status": "NO_RESERVATION"}
    if reservation_id is not None:
        if launch_evidence is None:
            raise ValueError("launch_evidence must be explicitly true or false")
        from personal import quota
        settlement = quota.reconcile(
            {"reservation_id": reservation_id, "model": step.get("model")},
            project=project, launch_evidence=bool(launch_evidence), evidence=reason)
        if not settlement.get("ok"):
            raise PermissionError("quota reconciliation failed: %s" % settlement.get("code"))
    step["status"] = "PENDING"
    step["reason_code"] = "MANUALLY_RECONCILED"
    step["error"] = f"{by}: {reason}"
    step.pop("quota_reservation_id", None)
    save_state(project, state)
    append_event(project, {"kind": "MANUAL_RECONCILE", "step_id": step_id,
                           "by": by, "reason": reason,
                           "launch_evidence": launch_evidence,
                           "settlement": settlement})
    return {"status": "RECONCILED", "step_id": step_id,
            "settlement": settlement}


def apply_review(project: Path, decision: str, evidence_path: Path | None) -> dict:
    state = load_state(project)
    if decision not in ("ACCEPTED", "REJECTED"):
        raise ValueError("decision must be ACCEPTED or REJECTED")
    if evidence_path is None:
        raise ValueError("Independent review evidence file is required; no auto-ACCEPTED path exists")
    doc = json.loads(Path(evidence_path).read_text(encoding="utf-8-sig"))
    review = doc.get("review", {})
    reviewer = doc.get("reviewer", {})
    if review.get("conclusion") != decision:
        raise ValueError("Evidence conclusion does not match requested decision")
    if not reviewer.get("id") or not reviewer.get("kind"):
        raise ValueError("Evidence must identify a real reviewer")
    recorded = {a["sha256"] for s in state["steps"] for a in s.get("artifacts", []) if a.get("sha256")}
    bound = doc.get("artifact_sha256") or doc.get("plan_sha256")
    if bound and bound not in recorded:
        raise ValueError("Evidence hash is not bound to any produced artifact")
    target = project / STATE_NAME / "reviews" / f"{decision}-{len(list((project / STATE_NAME / 'reviews').glob('*')))+1:02d}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    state["review"]["status"] = decision
    independent = ("independent" in str(reviewer.get("kind", "")).lower()
                   or "independent" in str(reviewer.get("relationship", "")).lower())
    state["review"]["independent_conclusion"] = decision if independent else "NOT_INDEPENDENT"
    state["review"]["evidence"] = str(target)
    save_state(project, state)
    append_event(project, {"kind": "REVIEW_DECISION", "decision": decision, "evidence": str(target),
                           "reviewer": reviewer.get("id"), "authentication": "SELF_DECLARED_NOT_VERIFIED"})
    return {"status": decision, "evidence": str(target), "reviewer_authentication": "SELF_DECLARED_NOT_VERIFIED"}


def status(project: Path) -> dict:
    state = load_state(project)
    steps = []
    for s in state["steps"]:
        steps.append({
            "step_id": s["step_id"], "title": s["title"], "agent": s["agent"],
            "depends_on": s["depends_on"], "status": s["status"], "attempt": s["attempt"],
            "reason_code": s["reason_code"], "artifacts": s["artifacts"],
            "run_id": s["run_id"], "error": s["error"],
            "role": s.get("role"), "task_type": s.get("task_type"),
            "model_requested": s.get("model_requested", "UNKNOWN"),
            "model_observed": s.get("model_observed", "UNKNOWN"),
            "metrics": s.get("metrics") or {},
            "started_at": s.get("started_at", ""), "finished_at": s.get("finished_at", ""),
            "session_id": s.get("antigravity_session_id", ""),
            "step_prompt": s.get("custom_prompt", ""),
            "history": s.get("attempt_history", []),
        })
    return {
        "schema": "agenthub.personal.status/1", "mode": state["mode"], "project": state["project"],
        "goal": state["goal"], "config": state["config"], "budget": state["budget"],
        "control": state["control"], "review": state["review"], "steps": steps,
    }


def logs(project: Path, step_id: str | None = None) -> str:
    path = Path(project).resolve() / STATE_NAME / "events.jsonl"
    if not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8").splitlines()
    if step_id:
        lines = [line for line in lines if step_id in line]
    return "\n".join(lines)


def artifacts(project: Path, step_id: str | None = None) -> dict:
    state = load_state(project)
    result = {}
    for s in state["steps"]:
        if step_id and s["step_id"] != step_id:
            continue
        result[s["step_id"]] = s["artifacts"]
    return result


def doctor() -> dict:
    checks = []
    py = sys.version_info
    checks.append({"name": "python", "status": "PASS" if py >= (3, 10) else "FAIL",
                   "detail": f"{py.major}.{py.minor}.{py.micro}"})
    # Optional checks never decide personal_ready: offline Local must remain
    # usable without the optional engine crypto package or AI clients.
    crypto_ok = True
    try:
        import cryptography  # noqa: F401
        checks.append({"name": "cryptography", "status": "PASS", "detail": cryptography.__version__})
    except Exception as exc:
        crypto_ok = False
        checks.append({"name": "cryptography", "status": "FAIL", "optional": True,
                       "detail": "可选依赖缺失（引擎 Ed25519 签名需要）：%s" % exc})
    try:
        out = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ENGINE / "agenthub.py"), "--version"],
                             capture_output=True, text=True, timeout=30,
                             env={**os.environ, "PYTHONPATH": os.pathsep.join([str(ENGINE), str(ROOT / "src")])})
        checks.append({"name": "engine_cli", "status": "PASS" if out.returncode == 0 else "FAIL",
                       "optional": not crypto_ok,
                       "detail": (out.stdout or out.stderr).strip()[-200:]})
    except Exception as exc:
        checks.append({"name": "engine_cli", "status": "FAIL", "optional": not crypto_ok, "detail": str(exc)})
    bridge_file = PERSONAL / "workers" / "bridge.py"
    checks.append({"name": "launch_broker_bridge",
                   "status": "PASS" if bridge_file.is_file() else "BLOCKED",
                   "detail": str(bridge_file)})
    try:
        ctx = _antigravity_context()
        checks.append({
            "name": "antigravity_native_cli",
            "status": "PASS" if ctx.get("context_ok") else "BLOCKED",
            "optional": not ctx.get("context_ok"),
            "detail": ctx.get("executable") or ctx.get("reason_detail"),
            "mode": ctx.get("mode"),
            "sha256": ctx.get("executable_sha256"),
            "block_reason": ctx.get("block_reason_code"),
        })
    except Exception as exc:
        checks.append({"name": "antigravity_native_cli", "status": "FAIL", "detail": str(exc)})
    try:
        client = _clients()
        probe = client.probe(include_version=False) if client else {}
        doubao = (probe.get("agents") or {}).get("doubao") or {}
        checks.append({"name": "doubao_cli", "status": "PASS" if doubao.get("executable") else "BLOCKED",
                       "optional": not doubao.get("executable"),
                       "detail": doubao.get("executable") or "not found"})
    except Exception as exc:
        checks.append({"name": "doubao_cli", "status": "FAIL", "detail": str(exc)})
    try:
        from personal import runtime as _runtime
        info = _runtime.describe()
        writable = os.access(_runtime.data_root(), os.W_OK)
        checks.append({"name": "runtime_separation",
                       "status": "PASS" if writable and (not info["frozen"] or str(info["data_root"]).lower()
                                                          not in str(info["app_root"]).lower()) else "FAIL",
                       "detail": info["data_root"], "frozen_tree": info["app_root"],
                       "frozen": info["frozen"]})
    except Exception as exc:
        checks.append({"name": "runtime_separation", "status": "FAIL", "detail": str(exc)})
    required_ok = all(c["status"] == "PASS" for c in checks if not c.get("optional"))
    optional_blocked = sorted(c["name"] for c in checks
                              if c.get("optional") and c["status"] != "PASS")
    return {"schema": "agenthub.personal.doctor/1", "mode": MODE, "checks": checks,
            "personal_ready": required_ok, "optional_blocked": optional_blocked,
            "required_rule": "personal_ready 只由必备项决定；在线客户端与可选依赖缺失不阻塞离线 Personal 档"}
