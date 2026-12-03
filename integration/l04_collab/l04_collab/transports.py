# -*- coding: utf-8 -*-
"""Transports: real Local execution, deterministic virtual workers, L01 seam.

Local
    Runs a real subprocess in the project directory.  This is how L04 proves
    the artifacts actually work; ``python -m unittest`` here is a real
    interpreter run, not a simulation.

VirtualWorker
    A deterministic stand-in for a model worker.  It writes declared fixture
    content and can return a scripted non-success verdict.  It is explicitly
    ``billing=virtual``: it stands for a worker start in the orchestration
    budget, never in the SQLite quota ledger, and it is refused outright when
    the workflow declares ``execution=production``.

L01Adapter
    The integration seam for the real adapters.  It is closed by default:
    without ``AGENTHUB_L04_ALLOW_REAL_MODEL=1`` it refuses before importing
    anything.  Even when enabled it only accepts an adapter that declares
    ``ADAPTER_INTERFACE = "agenthub.adapter/1"`` and the same client id.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from l04_collab import state
from l04_collab.k08base import fixtures

LOCAL = "local"


class TransportError(RuntimeError):
    pass


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_target(project: Path, rel_path: str) -> Path:
    from l04_collab import paths
    if not paths.is_inside(project, project / rel_path):
        raise TransportError("path escapes the project: %s" % rel_path)
    return (project / rel_path).resolve()


class LocalTransport:
    kind = "local"
    billing = "none"
    launch_model = False

    def execute(self, request: dict) -> dict:
        project = Path(request["project"]).resolve()
        run_id = request.get("run_id") or ""
        step_id = request.get("step_id") or "step"
        log_dir = project / "results" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = log_dir / ("%s.out" % step_id)
        stderr_path = log_dir / ("%s.err" % step_id)

        checks = request.get("checks") or []
        actions = request.get("actions") or []
        if any(str(a.get("op")) == "compose_summary" for a in actions):
            return self._compose_summary(project, request, stdout_path, stderr_path)
        if checks:
            return self._checks(project, checks, request, stdout_path, stderr_path)

        command = request.get("command") or []
        if not command:
            return {"status": "BLOCKED", "reason_code": "LOCAL_COMMAND_MISSING",
                    "detail": "no command and no checks for a Local step",
                    "launch_started": False}
        timeout = float(request.get("timeout") or 120.0)
        environment = {**os.environ, "PYTHONIOENCODING": "utf-8",
                       "AGENTHUB_L04_STEP": step_id, "AGENTHUB_L04_RUN": run_id}
        try:
            proc = subprocess.run(command, cwd=str(project), capture_output=True,
                                  text=True, timeout=timeout, env=environment)
        except subprocess.TimeoutExpired as exc:
            stdout_path.write_text(str(exc.stdout or ""), encoding="utf-8")
            stderr_path.write_text(str(exc.stderr or ""), encoding="utf-8")
            return {"status": "FAILED", "reason_code": "LOCAL_TIMEOUT",
                    "detail": "command exceeded %.1fs" % timeout,
                    "launch_started": True,
                    "launch_evidence": "subprocess started",
                    "artifacts": request.get("expected_artifacts") or []}
        stdout_path.write_text(proc.stdout or "", encoding="utf-8")
        stderr_path.write_text(proc.stderr or "", encoding="utf-8")
        artifacts = [{"path": p} for p in (request.get("expected_artifacts") or [])]
        artifacts.append({"path": stdout_path.relative_to(project).as_posix()})
        artifacts.append({"path": stderr_path.relative_to(project).as_posix()})
        if proc.returncode != 0:
            return {"status": "FAILED", "reason_code": "LOCAL_COMMAND_FAILED",
                    "detail": "exit=%d" % proc.returncode,
                    "launch_started": True, "launch_evidence": "subprocess started",
                    "artifacts": artifacts,
                    "stdout_sha256": _sha256_file(stdout_path),
                    "stderr_sha256": _sha256_file(stderr_path)}
        return {"status": "RESULT_READY", "reason_code": "",
                "detail": "exit=0", "launch_started": True,
                "launch_evidence": "subprocess started",
                "artifacts": artifacts,
                "stdout_sha256": _sha256_file(stdout_path),
                "stderr_sha256": _sha256_file(stderr_path)}

    def _compose_summary(self, project, request, stdout_path, stderr_path):
        doc = state.read_state(project)
        review = doc.get("review") or {}
        lines = ["# 交付汇总", "",
                 "计划: %s" % ((doc.get("config") or {}).get("l04_plan") or {}).get("plan_id", ""),
                 "", "| 步骤 | 角色 | 执行者 | 状态 | 产物 |", "| --- | --- | --- | --- | --- |"]
        for step in doc.get("steps") or []:
            artifacts = ", ".join(a.get("path") or "" for a in step.get("artifacts") or [])
            lines.append("| %s | %s | %s | %s | %s |" %
                         (step.get("step_id"), step.get("role"), step.get("agent"),
                          step.get("status"), artifacts))
        lines += ["", "审查: %s" % review.get("status", "PENDING"),
                  "独立结论: %s" % review.get("independent_conclusion", ""), ""]
        target = _safe_target(project, "results/FINAL_DELIVERY.md")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(lines), encoding="utf-8")
        stdout_path.write_text("\n".join(lines), encoding="utf-8")
        stderr_path.write_text("", encoding="utf-8")
        return {"status": "RESULT_READY", "reason_code": "",
                "detail": "summary composed from durable state",
                "launch_started": True, "launch_evidence": "local compose",
                "artifacts": [{"path": "results/FINAL_DELIVERY.md",
                               "sha256": _sha256_file(target),
                               "bytes": target.stat().st_size}],
                "stdout_sha256": _sha256_file(stdout_path)}

    def _checks(self, project, checks, request, stdout_path, stderr_path):
        failures = []
        lines = []
        for check in checks:
            op = str(check.get("op") or "")
            rel = str(check.get("path") or "")
            try:
                path = _safe_target(project, rel)
            except TransportError as exc:
                failures.append("%s: %s" % (op, exc))
                continue
            if op == "assert_file":
                if not path.is_file():
                    failures.append("missing file %s" % rel)
                else:
                    lines.append("file ok %s sha256=%s" % (rel, _sha256_file(path)))
            elif op == "assert_contains":
                text = path.read_text(encoding="utf-8") if path.is_file() else ""
                if check.get("text") not in text:
                    failures.append("missing text in %s" % rel)
                else:
                    lines.append("text ok %s" % rel)
            elif op == "assert_not_contains":
                text = path.read_text(encoding="utf-8") if path.is_file() else ""
                if check.get("text") in text:
                    failures.append("forbidden text present in %s" % rel)
                else:
                    lines.append("absence ok %s" % rel)
            elif op == "json_equals":
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    failures.append("not json %s" % rel)
                    continue
                got = doc
                for key in str(check.get("path_key") or "").split("."):
                    if key:
                        got = got.get(key) if isinstance(got, dict) else None
                if got != check.get("value"):
                    failures.append("%s=%r expected %r" % (key, got, check.get("value")))
                else:
                    lines.append("json ok %s" % rel)
            elif op == "hash_matches":
                if not path.is_file():
                    failures.append("missing file %s" % rel)
                elif _sha256_file(path) != check.get("sha256"):
                    failures.append("sha256 mismatch %s" % rel)
                else:
                    lines.append("hash ok %s" % rel)
            else:
                failures.append("unknown check op %r" % op)
        body = "\n".join(lines + failures) + "\n"
        stdout_path.write_text(body, encoding="utf-8")
        stderr_path.write_text("", encoding="utf-8")
        if failures:
            return {"status": "REJECTED", "reason_code": "LOCAL_CHECK_FAILED",
                    "detail": "; ".join(failures), "launch_started": True,
                    "launch_evidence": "deterministic checks executed",
                    "artifacts": [{"path": p} for p in (request.get("expected_artifacts") or [])],
                    "stdout_sha256": _sha256_file(stdout_path)}
        return {"status": "RESULT_READY", "reason_code": "",
                "detail": "all checks passed", "launch_started": True,
                "launch_evidence": "deterministic checks executed",
                "artifacts": [{"path": p} for p in (request.get("expected_artifacts") or [])],
                "stdout_sha256": _sha256_file(stdout_path)}


class VirtualWorkerTransport:
    kind = "virtual"
    billing = "virtual"
    launch_model = True

    def __init__(self, spec: dict):
        self.spec = dict(spec or {})
        self.client = str(self.spec.get("client") or "")
        self.vendor = str(self.spec.get("vendor") or self.client)
        self.lab_only = True

    def execute(self, request: dict) -> dict:
        project = Path(request["project"]).resolve()
        started = state.now()
        written = []
        verdict = None
        try:
            for action in request.get("actions") or []:
                op = str(action.get("op") or "")
                rel = str(action.get("path") or "")
                if op in ("write", "write_text"):
                    target = _safe_target(project, rel)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if op == "write":
                        text = fixtures.render(str(action.get("template") or ""))
                    else:
                        text = str(action.get("text") or "")
                    target.write_text(text, encoding="utf-8")
                    written.append({"path": rel, "sha256": _sha256_file(target),
                                    "bytes": target.stat().st_size})
                elif op == "patch_replace":
                    target = _safe_target(project, rel)
                    text = target.read_text(encoding="utf-8") if target.is_file() else ""
                    old = str(action.get("old") or "")
                    if old not in text:
                        return {"status": "FAILED", "reason_code": "PATCH_ANCHOR_MISSING",
                                "detail": "anchor not found in %s" % rel,
                                "launch_started": True, "artifacts": written}
                    target.write_text(text.replace(old, str(action.get("new") or ""), 1),
                                      encoding="utf-8")
                    written.append({"path": rel, "sha256": _sha256_file(target),
                                    "bytes": target.stat().st_size})
                elif op == "copy":
                    source = _safe_target(project, str(action.get("from") or ""))
                    target = _safe_target(project, rel)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(str(source), str(target))
                    written.append({"path": rel, "sha256": _sha256_file(target),
                                    "bytes": target.stat().st_size})
                elif op == "review_evidence":
                    evidence = self._review_evidence(project, action, request)
                    written.append({"path": evidence["path"],
                                    "sha256": evidence["sha256"],
                                    "bytes": evidence["bytes"]})
                    for extra in evidence.get("extra_paths") or []:
                        written.append(extra)
                    verdict = {"status": ("RESULT_READY"
                                          if evidence["conclusion"] == "ACCEPTED"
                                          else "REJECTED"),
                               "reason_code": (""
                                               if evidence["conclusion"] == "ACCEPTED"
                                               else "REVIEW_REJECTED"),
                               "conclusion": evidence["conclusion"],
                               "detail": "reviewer wrote evidence bound to the live run"}
                elif op == "result":
                    verdict = dict(action)
                    verdict.pop("op", None)
                elif op == "sleep":
                    import time
                    time.sleep(float(action.get("seconds") or 0.05))
                else:
                    return {"status": "FAILED", "reason_code": "UNKNOWN_ACTION",
                            "detail": "unknown virtual action %r" % op,
                            "launch_started": True, "artifacts": written}
        except (OSError, KeyError, ValueError) as exc:
            return {"status": "FAILED", "reason_code": "VIRTUAL_ACTION_FAILED",
                    "detail": "%s: %s" % (type(exc).__name__, exc),
                    "launch_started": True, "artifacts": written}

        request_fact = {
            "schema": "l04.virtual-launch/1",
            "client": self.client,
            "vendor": self.vendor,
            "run_id": request.get("run_id"),
            "step_id": request.get("step_id"),
            "started_at": started,
            "sha256": _sha256_text(json.dumps(request, sort_keys=True,
                                              ensure_ascii=False, default=str)),
            "note": "SIMULATED worker start; no network request, no model",
        }
        if verdict is not None:
            status = str(verdict.get("status") or "FAILED").upper()
            return {"status": status,
                    "reason_code": str(verdict.get("reason_code") or "VIRTUAL_VERDICT"),
                    "detail": str(verdict.get("detail") or verdict.get("conclusion") or ""),
                    "conclusion": verdict.get("conclusion"),
                    "review": verdict.get("review"),
                    "launch_started": True,
                    "launch_fact": request_fact,
                    "launch_evidence": "virtual worker start",
                    "artifacts": written + [
                        {"path": a.get("path")} for a in (verdict.get("extra_artifacts") or [])]}
        return {"status": "RESULT_READY", "reason_code": "",
                "detail": "virtual worker completed",
                "launch_started": True,
                "launch_fact": request_fact,
                "launch_evidence": "virtual worker start",
                "artifacts": written,
                "stdout_sha256": request_fact["sha256"],
                "stderr_sha256": _sha256_text("")}

    def _review_evidence(self, project: Path, action: dict, request: dict) -> dict:
        conclusion = str(action.get("conclusion") or "ACCEPTED").upper()
        targets = []
        for rel in action.get("targets") or []:
            path = _safe_target(project, str(rel))
            if not path.is_file():
                raise TransportError("review target missing: %s" % rel)
            targets.append({"path": str(rel), "sha256": _sha256_file(path)})
        doc = {
            "schema": "l04.review.evidence/1",
            "run_id": request.get("run_id"),
            "step_id": request.get("step_id"),
            "reviewer": {
                # The lab may deliberately claim a different reviewer identity to
                # prove L04 verifies evidence, not the client label.
                "id": str(action.get("reviewer_id") or self.client),
                "kind": "virtual_worker",
                "vendor": str(action.get("reviewer_vendor") or self.vendor),
                "model": request.get("model") or "virtual/model",
            },
            "review": {"conclusion": conclusion},
            "conclusion": conclusion,
            "targets": targets,
            "artifact_sha256": targets[0]["sha256"] if targets else None,
            "note": "SIMULATED review; identity binding is verified by L04 before use",
            "created_at": state.now(),
        }
        body = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        primary = _safe_target(project, str(action.get("path") or "results/review.json"))
        primary.parent.mkdir(parents=True, exist_ok=True)
        primary.write_text(body, encoding="utf-8")
        evidence_rel = str(action.get("evidence_path") or "")
        extras = []
        if evidence_rel:
            evidence = _safe_target(project, evidence_rel)
            evidence.parent.mkdir(parents=True, exist_ok=True)
            evidence.write_text(body, encoding="utf-8")
            extras.append({"path": evidence.relative_to(project).as_posix(),
                           "sha256": _sha256_file(evidence),
                           "bytes": evidence.stat().st_size})
        return {"path": primary.relative_to(project).as_posix(),
                "sha256": _sha256_file(primary),
                "bytes": primary.stat().st_size,
                "extra_paths": extras,
                "conclusion": conclusion}


ADAPTER_INTERFACE = "agenthub.adapter/1"


class L01AdapterTransport:
    kind = "l01_adapter"
    billing = "billable"
    launch_model = True

    def __init__(self, spec: dict):
        self.spec = dict(spec or {})
        self.client = str(self.spec.get("client") or "")

    def enabled(self) -> bool:
        return os.environ.get("AGENTHUB_L04_ALLOW_REAL_MODEL") == "1"

    def load(self):
        name = str(self.spec.get("adapter") or "").strip()
        if not name:
            raise TransportError("ADAPTER_NOT_INSTALLED")
        try:
            module = importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - fail closed with the code
            raise TransportError("ADAPTER_NOT_INSTALLED: %s: %s"
                                 % (type(exc).__name__, exc))
        if getattr(module, "ADAPTER_INTERFACE", None) != ADAPTER_INTERFACE:
            raise TransportError("ADAPTER_CONTRACT_INVALID: missing %s"
                                 % ADAPTER_INTERFACE)
        declared = str(getattr(module, "CLIENT", "") or "").strip()
        if declared and declared != self.client:
            raise TransportError("ADAPTER_CLIENT_MISMATCH: %r != %r"
                                 % (declared, self.client))
        if not hasattr(module, "execute_step"):
            raise TransportError("ADAPTER_CONTRACT_INVALID: execute_step missing")
        return module

    def execute(self, request: dict) -> dict:
        if not self.enabled():
            return {"status": "BLOCKED", "reason_code": "REAL_MODEL_BLOCKED",
                    "detail": ("real online adapter is closed in this lab run; "
                               "set AGENTHUB_L04_ALLOW_REAL_MODEL=1 only when "
                               "the quota gate and an authorized project exist"),
                    "launch_started": False, "artifacts": []}
        try:
            module = self.load()
        except TransportError as exc:
            return {"status": "BLOCKED", "reason_code": str(exc).split(":")[0],
                    "detail": str(exc), "launch_started": False, "artifacts": []}
        try:
            result = module.execute_step(dict(request))
        except Exception as exc:  # noqa: BLE001 - an unknown failure is UNCERTAIN
            return {"status": "UNCERTAIN", "reason_code": "ADAPTER_RAISED",
                    "detail": "%s: %s" % (type(exc).__name__, exc),
                    "launch_started": True, "artifacts": []}
        if not isinstance(result, dict):
            return {"status": "UNCERTAIN", "reason_code": "ADAPTER_BAD_RESULT",
                    "detail": "adapter did not return a mapping",
                    "launch_started": True, "artifacts": []}
        return result


class FixtureAdapterTransport(L01AdapterTransport):
    """An explicitly declared local fixture adapter.

    It writes a real artifact and is verified by Local, but it is never counted
    as an online model call and never opens a network connection.  A real
    adapter cannot be smuggled in: the module must declare ``FIXTURE = True``.
    """
    kind = "l01_fixture"
    billing = "fixture"

    def enabled(self) -> bool:
        return True

    def load(self):
        module = super().load()
        if getattr(module, "FIXTURE", False) is not True:
            raise TransportError("ADAPTER_NOT_FIXTURE: module did not declare FIXTURE=True")
        return module

    def execute(self, request: dict) -> dict:
        try:
            module = self.load()
        except TransportError as exc:
            return {"status": "BLOCKED", "reason_code": str(exc).split(":")[0],
                    "detail": str(exc), "launch_started": False, "artifacts": []}
        try:
            result = module.execute_step(dict(request))
        except Exception as exc:  # noqa: BLE001
            return {"status": "UNCERTAIN", "reason_code": "ADAPTER_RAISED",
                    "detail": "%s: %s" % (type(exc).__name__, exc),
                    "launch_started": True, "artifacts": []}
        if not isinstance(result, dict):
            return {"status": "UNCERTAIN", "reason_code": "ADAPTER_BAD_RESULT",
                    "detail": "adapter did not return a mapping",
                    "launch_started": True, "artifacts": []}
        result.setdefault("simulated", True)
        result.setdefault("fixture", True)
        return result


def build(client_spec: dict, workflow=None):
    cls = str((client_spec or {}).get("billing") or "").strip().lower()
    client = str((client_spec or {}).get("client") or "").lower()
    if client == LOCAL:
        return LocalTransport()
    if cls in ("virtual", "fake", "simulated"):
        execution = str((workflow or {}).get("execution") or "lab").lower()
        if execution == "production":
            raise TransportError("virtual worker is refused in production execution")
        return VirtualWorkerTransport(client_spec)
    if cls in ("fixture", "l01_fixture"):
        return FixtureAdapterTransport(client_spec)
    if cls in ("online", "billable", "paid", "subscription"):
        return L01AdapterTransport(client_spec)
    raise TransportError("no transport for client %r (billing=%r)"
                         % (client_spec.get("client"), cls))
