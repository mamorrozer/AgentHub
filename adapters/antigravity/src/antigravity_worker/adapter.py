# -*- coding: utf-8 -*-
"""Antigravity Worker adapters implementing the 8-method AgentHub Worker contract.

1. ``AntigravityCliWorkerAdapter`` (``antigravity-cli``):
   Subclasses ``agenthub_workers.base.CliWorkerAdapter`` and delegates every
   process launch to the injected Host Launch Broker (``Task27HostBrokerBridge``
   or ``PersonalLocalHostBroker``) using the real standalone ``agy.exe`` v1.5.x
   headless CLI (``--output-format stream-json|json``, ``--conversation``,
   ``--model``, ``--mode accept-edits|plan``).
2. ``AntigravityLocalSessionAdapter`` (``antigravity-local``):
   Retained verified desktop-session fallback connecting to the local
   Antigravity 2.0 Language Server ``ConversationService`` over Connect HTTP+JSON.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from antigravity_worker import bootstrap  # noqa: F401
from agenthub_workers.base import BaseWorkerAdapter, CliWorkerAdapter, OPERATIONS, _hash_value
from agenthub_workers.budget import BudgetError, BudgetLedger
from agenthub_workers.ids import IdentityError, identity, run_dir_name, validate_task
from agenthub_workers.manifest import (
    ManifestError,
    collect_artifacts,
    normalize_expected_artifacts,
    stage_inputs,
    write_artifact_manifest,
)
from agenthub_workers.status import CLEANABLE_STATUSES, NO_REPLAY_STATUSES
from agenthub_workers.stdio import read_text
from agenthub_workers.storage import atomic_write_json, path_lock, sha256_file, utc_now

from .commands import build_agy_cli_argv
from .models import resolve_model_config
from .parsers import classify_cli_error, parse_agy_stdout, parse_conversation_state
from .routing import build_model_telemetry, resolve_route


def _stage_work_inputs_and_snapshot(
    task: dict[str, Any],
    staged_inputs: list[dict[str, Any]],
    run_root: Path,
    work_dir: Path,
    *,
    skip_existing_snapshot: bool = False,
) -> None:
    """Expose staged inputs (preserving relative paths + unique basename aliases) and project snapshot."""
    input_dir = (work_dir / "inputs").resolve()
    input_dir.mkdir(parents=True, exist_ok=True)
    name_counts = Counter(str(entry.get("source_name") or "") for entry in staged_inputs)
    for entry in staged_inputs:
        src = run_root / entry["path"]
        if not src.is_file():
            continue
        source_name = str(entry.get("source_name") or src.name)
        rel = str(entry.get("source_relpath") or source_name).strip().replace("\\", "/").lstrip("./")
        rel_dst = (input_dir / rel).resolve()
        if not rel_dst.is_relative_to(input_dir):
            raise ManifestError("staged input escapes inputs directory: %s" % rel)
        rel_dst.parent.mkdir(parents=True, exist_ok=True)
        if not rel_dst.exists():
            shutil.copyfile(src, rel_dst)
        if name_counts[source_name] == 1 and rel != source_name:
            flat_dst = input_dir / source_name
            if not flat_dst.exists():
                shutil.copyfile(src, flat_dst)

    project_path = task.get("project_path")
    if not project_path and task.get("cwd"):
        cwd_path = Path(str(task["cwd"]))
        project_path = cwd_path.parents[4] if len(cwd_path.parents) >= 5 else None
    project_root = Path(str(project_path)) if project_path else None
    if project_root is None or not project_root.is_dir():
        return
    for sub in ("inputs", "include", "src", "tests", "results"):
        source_dir = project_root / sub
        if not source_dir.is_dir():
            continue
        for item in source_dir.rglob("*"):
            if not item.is_file() or item.is_symlink():
                continue
            target = work_dir / item.relative_to(project_root)
            target.parent.mkdir(parents=True, exist_ok=True)
            if skip_existing_snapshot and target.exists():
                continue
            if not target.exists():
                shutil.copyfile(item, target)


def _augment_prompt_with_manifest(
    prompt: str,
    task: dict[str, Any],
    *,
    mode: str | None,
    max_len: int = 3950,
) -> str:
    """Append concise staged-input and expected-output manifest for headless workers."""
    base = str(prompt or "")
    inputs = task.get("inputs") or []
    expected = task.get("expected_artifacts") or []
    if not inputs and mode != "accept-edits":
        return base
    staged_paths = []
    for entry in inputs:
        if isinstance(entry, dict):
            rel = entry.get("source_relpath") or entry.get("source_name")
            if not rel and entry.get("path"):
                rel = Path(str(entry["path"])).name
            if rel:
                staged_paths.append(f"inputs/{str(rel).lstrip('./')}")
        elif isinstance(entry, str):
            staged_paths.append(f"inputs/{Path(entry).name}")
    out_paths = [
        str(e["path"] if isinstance(e, dict) else e)
        for e in expected
        if (e.get("path") if isinstance(e, dict) else e)
    ]
    parts = []
    if staged_paths:
        parts.append("[Staged Inputs: " + ", ".join(staged_paths) + "]")
    if out_paths and inputs:
        parts.append("[Expected Outputs: " + ", ".join(out_paths) + "]")
    if mode == "accept-edits" and inputs and "mcp_*" not in base:
        parts.append("[Headless Constraint: Use ONLY built-in read/write tools; do NOT call mcp_* tools]")
    if not parts:
        return base
    suffix = " ".join(parts)
    candidate = f"{base} {suffix}"
    if len(candidate) <= max_len:
        return candidate
    if staged_paths:
        compact = "[Staged Inputs: " + ", ".join(staged_paths[:12]) + "]"
        if len(base) + 1 + len(compact) <= max_len:
            return f"{base} {compact}"
    return base


def _snapshot_work_outputs(work_dir: Path, run_root: Path, expected_artifacts: list[dict[str, Any]]) -> list[str]:
    """Copy declared artifacts from work_dir (or work_dir/outputs) into run_root/outputs."""
    copied: list[str] = []
    work_resolved = work_dir.resolve()
    out_root = (run_root / "outputs").resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    for entry in expected_artifacts:
        rel = entry["path"] if isinstance(entry, dict) else str(entry)
        dst = out_root / rel
        if dst.is_file() and not dst.is_symlink():
            copied.append(rel)
            continue
        candidates = (work_dir / "outputs" / rel, work_dir / rel)
        for src in candidates:
            try:
                resolved = src.resolve()
                resolved.relative_to(work_resolved)
                if src.is_symlink() or (hasattr(src, "is_junction") and src.is_junction()):
                    continue
                if resolved.is_file() and not resolved.is_symlink():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(resolved, dst)
                    copied.append(rel)
                    break
            except (OSError, ValueError):
                continue
    return copied


def _safe_identity(task: dict[str, Any] | None, client_id: str) -> dict[str, Any]:
    if not task:
        return {
            "leader_task_id": None, "plan_id": None, "step_id": None,
            "run_id": None, "attempt_id": None, "task_id": None, "client_id": client_id,
        }
    try:
        return identity(task)
    except (IdentityError, KeyError, TypeError, ValueError):
        return {
            "leader_task_id": task.get("leader_task_id") or task.get("task_id"),
            "plan_id": task.get("plan_id"),
            "step_id": task.get("step_id"),
            "run_id": task.get("run_id"),
            "attempt_id": task.get("attempt_id"),
            "task_id": task.get("task_id"),
            "client_id": task.get("client_id") or client_id,
        }


class AntigravityCliWorkerAdapter(CliWorkerAdapter):
    """Launch-Broker-backed adapter for the real standalone ``agy.exe`` CLI."""

    adapter_id = "antigravity-cli-adapter"
    client_id = "antigravity-cli"
    client_kind = "stdio-stream-json"
    auto_dispatch_candidate = True
    supported = True

    def _identity(self, task):
        return _safe_identity(task, self.client_id)

    def _resolve_task_model(self, task: dict[str, Any] | None = None) -> dict[str, Any]:
        task_dict = dict(task or {})
        profile = task_dict.get("routing_profile") or task_dict.get("role") or self.config.get("routing_profile")
        if profile and not task_dict.get("model"):
            return resolve_route(
                str(profile),
                config=self.config,
                task=task_dict,
                implemented_by_family=task_dict.get("implemented_by_family"),
            )
        return resolve_model_config(self.config, task_dict)

    def _task_from_state(self, document):
        task = super()._task_from_state(document)
        request = document.get("request") or {}
        if request.get("session_id") and not task.get("session_id"):
            task["session_id"] = request["session_id"]
        argv = (request.get("launch_request") or {}).get("argv") or []
        for idx, token in enumerate(argv):
            if token == "--model" and idx + 1 < len(argv):
                task["model"] = argv[idx + 1]
            elif token == "--effort" and idx + 1 < len(argv):
                task["effort"] = argv[idx + 1]
            elif token == "--mode" and idx + 1 < len(argv):
                task["mode"] = argv[idx + 1]
            elif token in {"--conversation", "--resume", "-r"} and idx + 1 < len(argv):
                task["session_id"] = argv[idx + 1]
        return task

    def doctor(self) -> dict[str, Any]:
        envelope = super().doctor()
        data = envelope.setdefault("data", {})
        data["requested_model"] = self.model_id
        data["client_version"] = self.client_version
        data["executable_sha256_pinned"] = bool(self.config.get("executable_sha256"))
        return envelope

    def _preflight(self) -> dict[str, Any]:
        try:
            self.model_info = self._resolve_task_model()
            self.model_id = self.model_info["model_id"]
        except ValueError as exc:
            text = str(exc)
            code = "CODEX_DISABLED" if "CODEX_DISABLED" in text else "MODEL_INVALID"
            return {"ok": False, "reason_code": code, "detail": text}
        return super()._preflight()

    def prepare(self, task: dict[str, Any]) -> dict[str, Any]:
        try:
            validate_task(task)
            resolved = self._resolve_task_model(task)
        except (IdentityError, ValueError) as exc:
            text = str(exc)
            code = "CODEX_DISABLED" if "CODEX_DISABLED" in text else (
                "MODEL_INVALID" if "MODEL_" in text or "EFFORT_" in text or "PAID_OVERAGE" in text
                else "INPUT_INVALID"
            )
            return self._base_envelope("prepare", task, "REJECTED", code, reason_detail=text)
        enriched = dict(task)
        enriched["model"] = resolved["model_id"]
        if resolved.get("effort") and not enriched.get("effort"):
            enriched["effort"] = resolved["effort"]
        try:
            prep = super().prepare(enriched)
        except ValueError as exc:
            text = str(exc)
            code = "PERMISSION_BYPASS_FORBIDDEN" if "PERMISSION_BYPASS_FORBIDDEN" in text else "INPUT_INVALID"
            return self._base_envelope("prepare", task, "REJECTED", code, reason_detail=text)
        if prep.get("status") == "PREPARED":
            self._populate_work_context(enriched, self._run_root(enriched) / "work")
        return prep

    def _populate_work_context(self, task: dict[str, Any], work_dir: Path) -> None:
        """Expose approved inputs and a read-only project snapshot in work/."""
        document = self._state_for(task).get()
        run_root = self._run_root(task)
        staged = (document.get("request") or {}).get("inputs") or []
        _stage_work_inputs_and_snapshot(
            task,
            staged,
            run_root,
            work_dir,
            skip_existing_snapshot=True,
        )
        project_path = task.get("project_path")
        if not project_path and task.get("cwd"):
            cwd_path = Path(str(task["cwd"]))
            project_path = cwd_path.parents[4] if len(cwd_path.parents) >= 5 else None
        project_root = Path(str(project_path)) if project_path else None
        if project_root is not None and project_root.is_dir():
            mcp_config = project_root / ".agents" / "mcp_config.json"
            if mcp_config.is_file():
                target = work_dir / ".agents" / "mcp_config.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(mcp_config, target)

    def build_argv(self, task: dict[str, Any], work_dir: Path, session_id: str | None) -> list[str]:
        effective_mode = task.get("mode") if task.get("mode") is not None else self.config.get("mode")
        prompt = _augment_prompt_with_manifest(task["prompt"], task, mode=effective_mode)
        return build_agy_cli_argv(
            self.config,
            cwd=work_dir,
            prompt=prompt,
            session_id=session_id,
            model=task.get("model"),
            effort=task.get("effort"),
            mode=task.get("mode"),
            json_schema=task.get("json_schema"),
            print_timeout=task.get("print_timeout"),
            sandbox=task.get("sandbox"),
        )

    def parse_stdout(
        self,
        stdout_text: str,
        stderr_text: str,
        exit_code: int | None,
        task: dict[str, Any],
    ) -> dict[str, Any]:
        resolved = self._resolve_task_model(task)
        return parse_agy_stdout(
            stdout_text,
            output_format=self.config.get("output_format"),
            expected_session=task.get("session_id"),
            expected_model=resolved["model_id"],
            requested_model=resolved.get("requested_model") or resolved["model_id"],
            expected_task_id=task["task_id"],
            allow_file_tools=bool(self.config.get("allow_file_tools", self.real_mode)),
            allow_mcp_tools=bool(self.config.get("allow_mcp_tools", False)),
            expected_cwd=str((self._run_root(task) / "work").resolve()),
            allow_tier_fallback=bool(self.config.get("allow_tier_fallback", False)),
            require_reported_model=bool(self.config.get("require_reported_model", False)),
            stderr_text=stderr_text,
        )

    def _ingest_terminal(self, state, response):
        if response.get("timed_out") is True or response.get("timeout") is True:
            state.transition(
                "TIMEOUT",
                "TIMEOUT",
                detail=response.get("detail") or "broker terminated process on wall-clock timeout",
                replay_allowed=False,
                next_attempt_required=True,
            )
            state.event("TIMEOUT_OBSERVED", {"exit_code": response.get("exit_code")})
            return self._envelope_for_state("poll", state)
        if response.get("cancelled") is True:
            state.transition(
                "CANCELLED",
                "CANCELLED",
                detail=response.get("detail") or "broker confirmed process cancellation",
                replay_allowed=False,
                next_attempt_required=True,
            )
            return self._envelope_for_state("poll", state)

        document = state.get()
        task = self._task_from_state(document)
        exit_code = response.get("exit_code")
        stdout_path = self._stdout_path(document, response)
        stderr_path = self._stderr_path(document, response)
        stdout_text = read_text(stdout_path) if stdout_path else ""
        stderr_text = read_text(stderr_path) if stderr_path else ""
        state.update(
            stdout_path=str(stdout_path) if stdout_path else None,
            stderr_path=str(stderr_path) if stderr_path else None,
        )

        parsed = self.parse_stdout(stdout_text, stderr_text, exit_code, task)

        # Classify quota/auth/model errors cleanly on non-zero exit or client error
        if exit_code not in (None, 0) or not parsed.get("ok"):
            reason_code = parsed.get("reason_code")
            detail = parsed.get("detail")
            if exit_code not in (None, 0) and reason_code in (None, "INVALID_JSON", "NO_TERMINAL_EVENT"):
                reason_code, detail = classify_cli_error(detail, stderr_text, exit_code=exit_code)
            elif exit_code not in (None, 0) and reason_code == "OK":
                reason_code, detail = classify_cli_error(None, stderr_text, exit_code=exit_code)

            resolved = self._resolve_task_model(task)
            tel = parsed.get("model_telemetry") or build_model_telemetry(
                resolved["model_id"],
                parsed.get("reported_model"),
                requested_effort=resolved.get("effort"),
            )
            report = parsed.get("client_report") or {
                "protocol": "agy-cli-error",
                "exit_code": exit_code,
                "requested_model": tel["requested_model"],
                "reported_model": tel["reported_model"],
                "usage": parsed.get("usage"),
                "paid_overage_enabled": False,
                "detail": detail,
            }
            if isinstance(report, dict):
                report.setdefault("requested_model", tel["requested_model"])
                report.setdefault("reported_model", tel["reported_model"])
                if parsed.get("usage") is not None and "usage" not in report:
                    report["usage"] = parsed.get("usage")
            if reason_code in {"QUOTA_EXHAUSTED", "UNAUTHENTICATED"}:
                state.transition(
                    "BLOCKED",
                    reason_code,
                    detail=detail,
                    session_id=parsed.get("session_id"),
                    client_report=report,
                    client_terminal=True,
                    replay_allowed=False,
                    next_attempt_required=True,
                )
                state.event(reason_code, {"exit_code": exit_code, "paid_overage_enabled": False})
                return self._envelope_for_state("poll", state)

            if reason_code == "CANCELLED":
                state.transition(
                    "CANCELLED",
                    "CANCELLED",
                    detail=detail,
                    session_id=parsed.get("session_id"),
                    client_report=report,
                    client_terminal=True,
                    replay_allowed=False,
                    next_attempt_required=True,
                )
                return self._envelope_for_state("poll", state)

            target_status = "FAILED" if exit_code not in (None, 0) else "REJECTED"
            state.transition(
                target_status,
                reason_code or "PROCESS_EXITED_NONZERO",
                detail=detail or f"client exit code {exit_code}",
                session_id=parsed.get("session_id"),
                client_report=report,
                client_terminal=True,
                replay_allowed=False,
                next_attempt_required=True,
            )
            state.event("PROCESS_EXIT", {"exit_code": exit_code, "reason_code": reason_code})
            return self._envelope_for_state("poll", state)

        # Success path: snapshot files written inside work/outputs/ into outputs/ before verification
        run_root = self._run_root(task)
        _snapshot_work_outputs(run_root / "work", run_root, document["request"]["expected_artifacts"])
        state.update(
            session_id=parsed.get("session_id"),
            client_report=parsed.get("client_report"),
            client_terminal=True,
        )
        artifact_result = collect_artifacts(run_root, document["request"]["expected_artifacts"], task)
        manifest_path = write_artifact_manifest(run_root, task, artifact_result)
        state.update(artifacts=artifact_result)
        if not artifact_result["verified"]:
            reason = next((a["reason"] for a in artifact_result["artifacts"] if a.get("reason")), "ARTIFACT_MISSING")
            detail = "declared artifact verification failed; client success is not accepted"
            stderr_excerpt = (stderr_text or "").strip()[-800:]
            if stderr_excerpt:
                from .parsers import _HEADLESS_MCP_DENY_PATTERNS
                if _HEADLESS_MCP_DENY_PATTERNS.search(stderr_excerpt):
                    reason = "HEADLESS_TOOL_PERMISSION_DENIED"
                    detail = f"headless tool permission denied ({reason}); stderr: {stderr_excerpt}"
                else:
                    detail = f"{detail} | stderr: {stderr_excerpt}"
            state.transition(
                "REJECTED",
                reason,
                detail=detail,
                replay_allowed=False,
                next_attempt_required=True,
                artifact_manifest=manifest_path.name,
            )
            return self._envelope_for_state("poll", state)
        state.transition(
            "RESULT_READY",
            "OK",
            replay_allowed=False,
            next_attempt_required=False,
            artifact_manifest=manifest_path.name,
        )
        state.event(
            "ARTIFACTS_VERIFIED",
            {
                "count": len(artifact_result["artifacts"]),
                "requested_model": parsed.get("requested_model"),
                "reported_model": parsed.get("reported_model"),
            },
        )
        return self._envelope_for_state("poll", state)

    def collect_artifacts(self, task: dict[str, Any]) -> dict[str, Any]:
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("collect_artifacts", task, "BLOCKED", "PROCESS_NOT_STARTED", reason_detail="no prepared attempt")
        request = document.get("request")
        if request:
            run_root = self._run_root(task)
            _snapshot_work_outputs(run_root / "work", run_root, request.get("expected_artifacts") or [])
        return super().collect_artifacts(task)

    def capabilities(self) -> dict[str, Any]:
        result = super().capabilities()
        result.update({
            "client_family": "Antigravity Native CLI (agy.exe v1.5.x)",
            "command_family": "agy.exe [--conversation <id>] --model <slug> --output-format stream-json|json -p <prompt>",
            "supports_models": ["gemini", "claude", "tier:flash_lite|flash|pro"],
            "supports_session_continuation": True,
            "supports_quota_classification": True,
            "paid_overage_enabled": False,
            "real_preconditions": [
                "standalone agy.exe executable with SHA-256 pin",
                "official account authentication via OS keyring",
                "single launch per attempt through Host Launch Broker",
            ],
        })
        return result


class AntigravityLocalSessionAdapter(BaseWorkerAdapter):
    """Verified desktop-session fallback adapter using Antigravity 2.0 ConversationService."""

    adapter_id = "antigravity-local-session-adapter"
    client_id = "antigravity-local"
    client_kind = "connect-http-conversation"
    auto_dispatch_candidate = True
    supported = True

    def __init__(
        self,
        config: dict[str, Any],
        broker: Any,
        state_root: Path | str,
        *,
        adapter_id: str | None = None,
        client_id: str | None = None,
        http_client: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    ):
        super().__init__(config, broker, state_root, adapter_id=adapter_id, client_id=client_id)
        self._http_client = http_client
        self.timeout_seconds = int(self.config.get("timeout_seconds", 120))

    def _identity(self, task):
        return _safe_identity(task, self.client_id)

    def _call_ls(self, method: str, payload: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        if self._http_client is not None:
            return self._http_client(method, payload, timeout)
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if not ls_addr or not csrf:
            raise RuntimeError("ANTIGRAVITY_LS_UNAVAILABLE: missing in-memory LS address or CSRF token")
        url = f"http://{ls_addr}/product.v1.ConversationService/{method}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:500] if exc.fp else ""
            raise RuntimeError(f"LS_HTTP_{exc.code}: {err_body or exc.reason}") from exc
        except Exception as exc:
            raise RuntimeError(f"LS_RPC_ERROR: {type(exc).__name__}: {exc}") from exc

    def _ls_available(self) -> tuple[bool, str | None]:
        if self._http_client is not None:
            return True, None
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if not ls_addr or not csrf:
            return False, "ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN is not set in environment"
        return True, None

    def _preflight(self) -> dict[str, Any]:
        try:
            model_info = resolve_model_config(self.config)
            self.model_id = model_info["model_id"]
        except ValueError as exc:
            text = str(exc)
            code = "CODEX_DISABLED" if "CODEX_DISABLED" in text else "MODEL_INVALID"
            return {"ok": False, "reason_code": code, "detail": text}

        if not self.real_mode and not self.test_only:
            return {"ok": False, "reason_code": "PREFLIGHT_NOT_APPROVED", "detail": "neither real_mode nor test_only is approved"}
        if self.config.get("enabled") is not True:
            return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE", "detail": "antigravity-local is disabled in configuration"}
        approval_key = "real_preflight_approved" if self.real_mode else "preflight_approved"
        if self.config.get(approval_key) is not True:
            return {"ok": False, "reason_code": "PREFLIGHT_NOT_APPROVED", "detail": f"{approval_key} is not approved"}
        exe = self.config.get("executable")
        exe_sha = None
        if exe:
            exe_path = Path(str(exe))
            if not exe_path.is_absolute() or not exe_path.is_file():
                return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE", "detail": "configured language_server executable is not an absolute regular file"}
            exe_sha = sha256_file(exe_path)
            pin = self.config.get("executable_sha256")
            if pin is not None and (not isinstance(pin, str) or pin.lower() != exe_sha.lower()):
                return {"ok": False, "reason_code": "BINARY_PIN_MISMATCH", "detail": "language_server SHA-256 does not match the pin"}

        if self._broker_error is not None or self._broker is None:
            return {"ok": False, "reason_code": "LAUNCH_BROKER_UNAVAILABLE", "detail": str(self._broker_error or "no Host broker")}
        broker_doctor = self._broker.doctor()
        if broker_doctor.get("status") not in {"SUPPORTED_TEST_ONLY", "READY", "SUPPORTED"}:
            return {"ok": False, "reason_code": "LAUNCH_BROKER_UNAVAILABLE", "detail": broker_doctor.get("detail") or broker_doctor.get("status")}

        ls_ok, ls_err = self._ls_available()
        if not ls_ok:
            return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE", "detail": ls_err}

        return {"ok": True, "reason_code": "OK", "executable_sha256": exe_sha, "broker": broker_doctor, "model": model_info}

    def doctor(self) -> dict[str, Any]:
        pre = self._preflight()
        status = "SUPPORTED" if (pre["ok"] and self.real_mode) else ("SUPPORTED_TEST_ONLY" if pre["ok"] else "BLOCKED")
        return self._base_envelope(
            "doctor", None, status, pre["reason_code"],
            reason_detail=pre.get("detail") or "Antigravity ConversationService fallback ready",
            data={
                "capabilities": self.capabilities(),
                "checks": {"executable_sha256": pre.get("executable_sha256"), "broker": pre.get("broker"), "ls_env_ready": pre["ok"], "model": pre.get("model")},
                "real_client_status": "VERIFIED" if (self.real_mode and pre["ok"]) else "NOT_RUN",
                "test_only": not self.real_mode,
                "model_request": "NONE",
            },
        )

    def capabilities(self) -> dict[str, Any]:
        return {
            "operation_contract": list(OPERATIONS),
            "client_family": "Antigravity 2.0 ConversationService (Fallback)",
            "transport": self.client_kind,
            "auto_dispatch_candidate": bool(self.auto_dispatch_candidate),
            "test_only_verified": bool(self.test_only) and not self.real_mode,
            "real_client_status": "VERIFIED" if self.real_mode else "NOT_RUN",
            "supports": {name: self.supported for name in OPERATIONS},
            "supports_models": ["gemini", "claude", "tier:flash_lite|flash|pro"],
            "cancel_rpc_supported": False,
            "paid_overage_enabled": False,
        }

    def prepare(self, task: dict[str, Any]) -> dict[str, Any]:
        try:
            validate_task(task)
            model_info = resolve_model_config(self.config, task)
        except (IdentityError, ValueError) as exc:
            text = str(exc)
            code = "CODEX_DISABLED" if "CODEX_DISABLED" in text else ("MODEL_INVALID" if "MODEL_" in text or "EFFORT_" in text or "PAID_OVERAGE" in text else "INPUT_INVALID")
            return self._base_envelope("prepare", task, "REJECTED", code, reason_detail=text)

        state = self._state_for(task)
        try:
            existing = state.get()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            return self._envelope_for_state("prepare", existing, status=existing["status"], reason_code="IDEMPOTENT_REPLAY", data={"idempotent": True})

        state.create(self.adapter_id)
        pre = self._preflight()
        if not pre["ok"]:
            state.transition("BLOCKED", pre["reason_code"], detail=pre.get("detail"))
            return self._envelope_for_state("prepare", state)

        try:
            expected = normalize_expected_artifacts(task["expected_artifacts"])
            staged_inputs = stage_inputs(self._run_root(task), task["inputs"])
        except ManifestError as exc:
            msg = str(exc)
            reason = "SENSITIVE_INPUT_REFUSED" if "SENSITIVE_INPUT_REFUSED" in msg else ("INPUT_HASH_MISMATCH" if "INPUT_HASH_MISMATCH" in msg else "INPUT_INVALID")
            state.transition("REJECTED", reason, detail=msg)
            return self._envelope_for_state("prepare", state)

        budget_max = (task.get("budget") or {}).get("max_launches", self.config.get("max_launches", 1))
        ledger = BudgetLedger(self._run_root(task), budget_max, test_only=not self.real_mode)
        try:
            reservation = ledger.reserve(task)
        except BudgetError as exc:
            state.transition("BLOCKED", "BUDGET_EXHAUSTED", detail=str(exc))
            return self._envelope_for_state("prepare", state, budget=ledger.snapshot())

        work_dir = self._run_root(task) / "work"
        output_dir = self._run_root(task) / "outputs"
        (work_dir / "outputs").mkdir(parents=True, exist_ok=True)
        _stage_work_inputs_and_snapshot(task, staged_inputs, self._run_root(task), work_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        project_id = task.get("project_id") or self.config.get("project_id") or os.environ.get("ANTIGRAVITY_PROJECT_ID") or ""
        prompt_sha = hashlib.sha256(task["prompt"].encode("utf-8")).hexdigest()
        local_request = {
            "schema": "agenthub.antigravity-session-request/1",
            "identity": identity(task),
            "prompt": task["prompt"],
            "prompt_sha256": prompt_sha,
            "inputs": staged_inputs,
            "expected_artifacts": expected,
            "model_id": model_info["model_id"],
            "requested_model": model_info["requested_model"],
            "model_family": model_info["family"],
            "project_id": project_id,
            "work_dir": str(work_dir.resolve()),
            "artifact_root": str((work_dir / "outputs").resolve()),
            "timeout_seconds": int(task.get("timeout_seconds") or self.timeout_seconds),
            "broker_status": pre["broker"].get("status"),
            "created_at": utc_now(),
            "test_only": not self.real_mode,
        }
        atomic_write_json(self._run_root(task) / "request.json", local_request)
        prepared = {
            "schema": "agenthub.antigravity-prepared-session/1",
            "prepared_id": "agsess-" + _hash_value(local_request)[:16],
            "model_id": model_info["model_id"],
            "project_id": project_id,
            "broker_doctor": pre["broker"],
            "host_authorized": True,
            "test_only": not self.real_mode,
        }
        state.update(request=local_request, budget=reservation["snapshot"], session_id=task.get("session_id"))
        state.transition("PREPARED", "OK", prepared=prepared, budget=reservation["snapshot"])
        state.event("PREPARED", {"requested_model": model_info["model_id"], "project_id": project_id})
        return self._envelope_for_state("prepare", state)

    def start(self, task: dict[str, Any]) -> dict[str, Any]:
        try:
            validate_task(task)
            state = self._state_for(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("start", task, "REJECTED", "INPUT_INVALID", reason_detail=str(exc))

        with path_lock(state.path):
            try:
                document = state.get()
            except FileNotFoundError:
                return self._base_envelope("start", task, "BLOCKED", "PROCESS_NOT_STARTED", reason_detail="prepare must be called first")
            if document["status"] == "RUNNING":
                return self._envelope_for_state("start", document, status="RUNNING", reason_code="IDEMPOTENT_REPLAY", data={"idempotent": True, "no_second_launch": True})
            if document["status"] in {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED"}:
                return self._envelope_for_state("start", document, status=document["status"], reason_code="IDEMPOTENT_REPLAY", data={"idempotent": True, "no_second_launch": True})
            if document["status"] in NO_REPLAY_STATUSES:
                return self._envelope_for_state("start", document, status=document["status"], reason_code="NO_SAFE_REPLAY", data={"idempotent": False, "no_second_launch": True, "next_attempt_required": True})
            if document["status"] != "PREPARED":
                return self._envelope_for_state("start", document, status=document["status"], reason_code="PROCESS_NOT_STARTED")

            req = document["request"]
            ledger = BudgetLedger(self._run_root(task), document["budget"]["max_launches"], test_only=not self.real_mode)
            payload: dict[str, Any] = {
                "title": f"AgentHub {task['task_id']} ({task['step_id']})",
                "model": req["model_id"],
                "tags": ["agenthub", f"task:{task['task_id']}", f"run:{task['run_id']}"],
                "prompt": [{"text": req["prompt"]}],
            }
            if req.get("project_id"):
                payload["projectId"] = req["project_id"]

            try:
                raw = self._call_ls("CreateConversation", payload, timeout=20.0)
                conv = parse_conversation_state(raw)
            except Exception as exc:
                msg = str(exc)
                if "LS_RPC_ERROR" in msg or "timed out" in msg.lower():
                    consumed = ledger.consume(task, reason="AMBIGUOUS_LS_START")
                    state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE", detail=msg, budget=consumed["snapshot"], replay_allowed=False, next_attempt_required=True)
                else:
                    code, _ = classify_cli_error(msg)
                    ledger.release(task, reason="CONVERSATION_CREATE_FAILED")
                    state.transition("BLOCKED" if code in {"QUOTA_EXHAUSTED", "UNAUTHENTICATED"} else "FAILED", code, detail=msg, budget=ledger.snapshot(), replay_allowed=False, next_attempt_required=True)
                return self._envelope_for_state("start", state)

            consumed = ledger.consume(task, reason="CONVERSATION_CREATED")
            launch_info = {
                "launch_id": conv["conversation_id"],
                "conversation_id": conv["conversation_id"],
                "requested_model": req["model_id"],
                "reported_model": conv.get("reported_model", "unknown"),
                "project_id": conv.get("project_id") or req.get("project_id"),
                "started_monotonic": time.monotonic(),
                "started_at": utc_now(),
                "run_state": conv["run_state"],
            }
            state.transition("RUNNING", "OK", session_id=conv["conversation_id"], launch=launch_info, budget=consumed["snapshot"])
            state.event("CONVERSATION_CREATED", {"conversation_id": conv["conversation_id"], "run_state": conv["run_state"], "requested_model": req["model_id"], "reported_model": conv.get("reported_model", "unknown")})
            return self._envelope_for_state("start", state)

    def _finalize_idle(self, state: Any, document: dict[str, Any], conv: dict[str, Any], op_name: str) -> dict[str, Any]:
        task = self._task_from_state(document)
        run_root = self._run_root(task)
        expected = document["request"]["expected_artifacts"]
        _snapshot_work_outputs(run_root / "work", run_root, expected)
        artifact_result = collect_artifacts(run_root, expected, task)
        manifest_path = write_artifact_manifest(run_root, task, artifact_result)
        tel = build_model_telemetry(document["request"].get("model_id"), conv.get("reported_model"))
        report = {
            "protocol": "antigravity-conversation-service",
            "conversation_id": conv["conversation_id"],
            "run_state": conv["run_state"],
            "requested_model": tel["requested_model"],
            "reported_model": tel["reported_model"],
            "summary": conv.get("summary"),
            "update_time": conv.get("update_time"),
        }
        state.update(client_report=report, client_terminal=True, artifacts=artifact_result)
        if not artifact_result["verified"]:
            reason = next((a["reason"] for a in artifact_result["artifacts"] if a.get("reason")), "ARTIFACT_MISSING")
            state.transition("REJECTED", reason, detail="declared artifact verification failed; conversation completion is not accepted", replay_allowed=False, next_attempt_required=True, artifact_manifest=manifest_path.name)
            return self._envelope_for_state(op_name, state)
        state.transition("RESULT_READY", "OK", replay_allowed=False, next_attempt_required=False, artifact_manifest=manifest_path.name)
        state.event("ARTIFACTS_VERIFIED", {"count": len(artifact_result["artifacts"])})
        return self._envelope_for_state(op_name, state)

    def poll(self, task: dict[str, Any]) -> dict[str, Any]:
        try:
            validate_task(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("poll", task, "REJECTED", "INPUT_INVALID", reason_detail=str(exc))
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("poll", task, "BLOCKED", "PROCESS_NOT_STARTED", reason_detail="no prepared attempt")
        if document["status"] != "RUNNING":
            return self._envelope_for_state("poll", document)
        conv_id = document.get("session_id") or (document.get("launch") or {}).get("conversation_id")
        if not conv_id:
            state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE", detail="missing conversation_id", replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("poll", state)
        try:
            conv = parse_conversation_state(self._call_ls("GetConversation", {"conversationId": conv_id}, timeout=15.0))
        except Exception as exc:
            state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE", detail=str(exc), replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("poll", state)

        run_state = conv["run_state"]
        started_mono = (document.get("launch") or {}).get("started_monotonic")
        elapsed = (time.monotonic() - float(started_mono)) if isinstance(started_mono, (int, float)) else 0.0
        timeout_sec = int((document.get("request") or {}).get("timeout_seconds") or self.timeout_seconds)

        if run_state == "RUN_STATE_IDLE":
            return self._finalize_idle(state, document, conv, "poll")
        if elapsed >= timeout_sec:
            try:
                self._call_ls("UpdateConversation", {"conversationId": conv_id, "annotations": {"archived": True}}, timeout=5.0)
            except Exception:
                pass
            state.transition("TIMEOUT", "TIMEOUT", detail=f"conversation remained {run_state} past {timeout_sec}s timeout", replay_allowed=False, next_attempt_required=True)
            state.event("TIMEOUT_OBSERVED", {"conversation_id": conv_id, "run_state": run_state, "elapsed_seconds": round(elapsed, 3)})
            return self._envelope_for_state("poll", state)
        return self._envelope_for_state("poll", document, status="RUNNING", reason_code="OK", data={"run_state": run_state, "elapsed_seconds": round(elapsed, 3)})

    def cancel(self, task: dict[str, Any]) -> dict[str, Any]:
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cancel", task, "BLOCKED", "PROCESS_NOT_STARTED", reason_detail="no prepared attempt")
        if document["status"] in {"CANCELLED", "CLEANED"}:
            return self._envelope_for_state("cancel", document, reason_code="IDEMPOTENT_REPLAY", data={"idempotent": True})
        if document["status"] == "PREPARED":
            ledger = BudgetLedger(self._run_root(task), document["budget"]["max_launches"], test_only=not self.real_mode)
            ledger.release(task, reason="CANCELLED_BEFORE_START")
            state.transition("CANCELLED", "CANCELLED", detail="cancelled before ConversationService CreateConversation", budget=ledger.snapshot(), replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("cancel", state)
        if document["status"] != "RUNNING":
            return self._envelope_for_state("cancel", document)
        conv_id = document.get("session_id")
        try:
            conv = parse_conversation_state(self._call_ls("GetConversation", {"conversationId": conv_id}, timeout=10.0))
        except Exception as exc:
            state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE", detail=str(exc), replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("cancel", state)
        if conv["run_state"] == "RUN_STATE_IDLE":
            return self._finalize_idle(state, document, conv, "cancel")
        archived = False
        try:
            self._call_ls("UpdateConversation", {"conversationId": conv_id, "annotations": {"archived": True}}, timeout=10.0)
            archived = True
        except Exception:
            archived = False
        state.transition("UNCERTAIN", "CONVERSATION_CANCEL_UNSUPPORTED_BY_LS", detail="ConversationService exposes no CancelConversation RPC; conversation archived without claiming execution halted", replay_allowed=False, next_attempt_required=True)
        return self._envelope_for_state("cancel", state, data={"archive_requested": archived, "live_run_state": conv["run_state"]})

    def reconcile(self, task: dict[str, Any], *, actor: str | None = None, note: str | None = None) -> dict[str, Any]:
        if not actor or not note:
            return self._base_envelope("reconcile", task, "BLOCKED", "INPUT_INVALID", reason_detail="explicit actor and note are required")
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("reconcile", task, "BLOCKED", "PROCESS_NOT_STARTED", reason_detail="no prepared attempt")
        conv_id = document.get("session_id")
        if not conv_id:
            return self._envelope_for_state("reconcile", document, status="UNCERTAIN", reason_code="UNKNOWN_REQUIRES_RECONCILE", detail="no conversation_id recorded to reconcile")
        try:
            conv = parse_conversation_state(self._call_ls("GetConversation", {"conversationId": conv_id}, timeout=15.0))
        except Exception as exc:
            return self._envelope_for_state("reconcile", document, status="UNCERTAIN", reason_code="UNKNOWN_REQUIRES_RECONCILE", detail=str(exc))
        decision = {"conversation_id": conv_id, "run_state": conv["run_state"], "update_time": conv.get("update_time")}
        evidence_sha = _hash_value({"decision": decision, "actor": actor, "note": note})
        receipt = {"schema": "agenthub.reconcile-receipt/1", "evidence_sha256": evidence_sha, "actor": actor, "note": note, "decision": decision, "at": utc_now(), "test_only": not self.real_mode}
        created, _ = state.add_reconcile_receipt(evidence_sha, receipt)
        if not created:
            return self._envelope_for_state("reconcile", state, reason_code="IDEMPOTENT_REPLAY", data={"idempotent": True, "evidence_sha256": evidence_sha})
        if document["status"] in {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT", "CLEANED", "BLOCKED"}:
            return self._envelope_for_state("reconcile", state, reason_code=document["reason_code"], data={"idempotent": False, "evidence_sha256": evidence_sha})
        if conv["run_state"] == "RUN_STATE_IDLE":
            self._finalize_idle(state, document, conv, "reconcile")
            return self._envelope_for_state("reconcile", state, data={"evidence_sha256": evidence_sha})
        state.transition("RUNNING", "OK", replay_allowed=False, next_attempt_required=False)
        return self._envelope_for_state("reconcile", state, data={"evidence_sha256": evidence_sha, "run_state": conv["run_state"]})

    def collect_artifacts(self, task: dict[str, Any]) -> dict[str, Any]:
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("collect_artifacts", task, "BLOCKED", "PROCESS_NOT_STARTED", reason_detail="no prepared attempt")
        request = document.get("request")
        if not request:
            return self._envelope_for_state("collect_artifacts", document, status="BLOCKED", reason_code="PROCESS_NOT_STARTED")
        run_root = self._run_root(task)
        _snapshot_work_outputs(run_root / "work", run_root, request["expected_artifacts"])
        return super().collect_artifacts(task)

    def cleanup(self, task: dict[str, Any]) -> dict[str, Any]:
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cleanup", task, "BLOCKED", "PROCESS_NOT_STARTED", reason_detail="no prepared attempt")
        if document["status"] == "CLEANED":
            return self._envelope_for_state("cleanup", document, reason_code="IDEMPOTENT_REPLAY", data={"idempotent": True})
        if document["status"] == "RUNNING" or document["status"] not in CLEANABLE_STATUSES:
            return self._envelope_for_state("cleanup", document, status="BLOCKED", reason_code="CLEANUP_REFUSED_NOT_TERMINAL")
        conv_id = document.get("session_id")
        archived = False
        if conv_id and self.config.get("archive_on_cleanup", True):
            try:
                self._call_ls("UpdateConversation", {"conversationId": conv_id, "annotations": {"archived": True}}, timeout=10.0)
                archived = True
            except Exception:
                archived = False
        if document["status"] == "PREPARED":
            ledger = BudgetLedger(self._run_root(task), document["budget"]["max_launches"], test_only=not self.real_mode)
            budget = ledger.release(task, reason="CLEANED_BEFORE_START")["snapshot"]
        else:
            budget = document.get("budget")
        previous = document["status"]
        state.transition("CLEANED", "CLEANED", previous_status=previous, replay_allowed=False, next_attempt_required=True, budget=budget, cleanup={"evidence_retained": True, "conversation_archived": archived})
        state.event("CLEANED", {"previous_status": previous, "evidence_retained": True, "conversation_archived": archived})
        return self._envelope_for_state("cleanup", state)


__all__ = ["AntigravityCliWorkerAdapter", "AntigravityLocalSessionAdapter"]
