# -*- coding: utf-8 -*-
"""Stable external client adapter contracts for AgentHub Leader Controller.

Reuses V1.3 ``personal.clients.registry`` and ``personal.routing``.
Provides an explicit extension hook (``register_external_adapter``) so TASK46
or future external clients can plug in without modifying core scheduling.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from personal import routing
from personal.clients import registry


@runtime_checkable
class ClientAdapterContract(Protocol):
    """Stable adapter contract for external workers (TASK46 compatible)."""

    client_id: str

    def capabilities(self) -> dict[str, Any]:
        """Return declared capabilities, supported roles, and cost/model notes."""
        ...

    def health(self) -> dict[str, Any]:
        """Return read-only availability status (never purchases quota or probes credentials)."""
        ...

    def build_launch_spec(self, prompt: str, workdir: str, *, model: str | None = None,
                          session_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Return ``{"ok": bool, "argv": list[str] | None, "reason_code": str | None, ...}``."""
        ...

    def parse_outcome(self, stdout: str, stderr: str, exit_code: int | None) -> dict[str, Any]:
        """Normalize raw client output to ``{status, summary, session_id, model_observed, usage}``."""
        ...

    def supports_resume(self) -> bool:
        """Whether this client supports resuming an existing session/conversation ID."""
        ...


@dataclass
class BuiltinClientAdapter:
    """Adapter wrapping existing V1.3 personal.clients.registry + routing."""

    client_id: str
    supported_roles: tuple[str, ...]
    supports_session_resume: bool = False
    cost_tier: str = "UNKNOWN"
    adapter_stage: str = "V1.3_INTEGRATED"
    custom_health_fn: Callable[[], dict[str, Any]] | None = None
    extra_meta: dict[str, Any] = field(default_factory=dict)

    def supports_resume(self) -> bool:
        return self.supports_session_resume

    def health(self) -> dict[str, Any]:
        if self.custom_health_fn is not None:
            return self.custom_health_fn()
        # C-007: ask the single authority instead of keeping a second,
        # hard-coded deny list.  The client_gate/registry layers consult the
        # same policy, so all three now agree.
        try:
            from personal import authorization

            decision = authorization.decide(
                client=self.client_id, entrypoint="controller",
                origin="client_adapters", allow_deferred_model=True)
            if not decision["allowed"]:
                return {
                    "client_id": self.client_id,
                    "available": False,
                    "status": "FORBIDDEN_POLICY",
                    "real_request_status": "FORBIDDEN_POLICY",
                    "block_reason": decision["reason"],
                    "reason_code": decision["code"],
                    "adapter_stage": self.adapter_stage,
                }
        except Exception as exc:  # noqa: BLE001 - gate unavailable => deny
            return {
                "client_id": self.client_id,
                "available": False,
                "status": "FORBIDDEN_POLICY",
                "real_request_status": "FORBIDDEN_POLICY",
                "block_reason": "AUTHORIZATION_UNAVAILABLE:%s" % type(exc).__name__,
                "adapter_stage": self.adapter_stage,
            }
        if self.client_id == "antigravity":
            st = registry._antigravity_state()
            return {
                "client_id": "antigravity",
                "available": st.get("status") == "AGY_CLI_READY",
                "status": st.get("status") or "UNKNOWN",
                "real_request_status": registry.REAL_REQUEST_STATUS.get("antigravity", "UNKNOWN"),
                "executable": st.get("agy_cli_executable"),
                "block_reason": st.get("block_reason"),
                "adapter_stage": self.adapter_stage,
                "discovered_models": [],
            }
        exe = registry._which(self.client_id) if self.client_id != "local" else None
        real_status = str(registry.REAL_REQUEST_STATUS.get(self.client_id, "UNKNOWN"))
        status = {
            "opencode": "INSTALLED" if exe else "NOT_FOUND",
            "doubao": "INSTALLED" if exe else "NOT_FOUND",
            "workbuddy": "INSTALLED_GUI_NO_HEADLESS_INTERFACE" if exe else "NOT_FOUND",
            "local": "AVAILABLE_IN_PROCESS",
        }.get(self.client_id, "UNKNOWN")
        available = (
            (self.client_id == "local")
            or (self.client_id == "doubao" and status == "INSTALLED" and real_status == "VERIFIED")
        )
        return {
            "client_id": self.client_id,
            "available": available,
            "status": status,
            "real_request_status": real_status,
            "executable": exe,
            "block_reason": registry._BLOCK_REASON.get(self.client_id),
            "adapter_stage": self.adapter_stage,
            "discovered_models": [],
        }

    def capabilities(self) -> dict[str, Any]:
        h = self.health()
        return {
            "client_id": self.client_id,
            "available": h["available"],
            "status": h["status"],
            "real_request_status": h["real_request_status"],
            "supported_roles": list(self.supported_roles),
            "supports_resume": self.supports_session_resume,
            "cost_tier": self.cost_tier,
            "adapter_stage": self.adapter_stage,
            "block_reason": h.get("block_reason"),
            "notes": dict(self.extra_meta),
        }

    def build_launch_spec(self, prompt: str, workdir: str, *, model: str | None = None,
                          session_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        try:
            from personal import authorization

            decision = authorization.decide(
                client=self.client_id, entrypoint="controller",
                origin="client_adapters", allow_deferred_model=True)
            if not decision["allowed"]:
                return {"ok": False, "argv": None,
                        "reason_code": decision["code"],
                        "detail": decision["reason"]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "argv": None,
                    "reason_code": "AUTHORIZATION_UNAVAILABLE",
                    "detail": "%s: %s" % (type(exc).__name__, exc)}
        if self.client_id == "opencode":
            return {"ok": False, "argv": None, "reason_code": "QUOTA_BLOCKED",
                    "detail": "OpenCode free usage limit reached; no auto-replay or purchase."}
        if self.client_id == "workbuddy":
            return {"ok": False, "argv": None, "reason_code": "MANUAL_REQUIRED",
                    "detail": "WorkBuddy requires manual handoff (TASK46 interface placeholder)."}
        if self.client_id == "local":
            return {"ok": True, "argv": None, "mode": "in_process_local", "reason_code": None}

        argv = registry.build_command(self.client_id, prompt, workdir,
                                      model=str(model or ""),
                                      effort=str(kwargs.get("reasoning_effort") or ""))
        if not argv:
            return {
                "ok": False,
                "argv": None,
                "reason_code": (registry.LAST_BLOCK_REASON.get(self.client_id) or "CLIENT_BLOCKED").split(":", 1)[0],
                "detail": registry.LAST_BLOCK_REASON.get(self.client_id) or f"{self.client_id} blocked",
            }
        if self.client_id == "antigravity" and model:
            # Replace model flag if caller requested an explicit Antigravity model (e.g. Gemini Neon)
            if "--model" in argv:
                idx = argv.index("--model")
                if idx + 1 < len(argv):
                    argv[idx + 1] = str(model)
            if session_id and "--conversation" not in argv:
                argv = [argv[0], "--conversation", str(session_id), *argv[1:]]
        return {"ok": True, "argv": argv, "reason_code": None, "model_requested": model or "default"}

    def parse_outcome(self, stdout: str, stderr: str, exit_code: int | None) -> dict[str, Any]:
        return {
            "status": "COMPLETED" if exit_code == 0 else "FAILED",
            "exit_code": exit_code,
            "summary": (stdout or stderr or "").strip()[:500],
            "session_id": None,
            "model_observed": "UNKNOWN",
            "usage": "UNKNOWN",
        }


_EXTERNAL_ADAPTERS: dict[str, ClientAdapterContract] = {}


def _default_adapters() -> dict[str, ClientAdapterContract]:
    return {
        "antigravity": BuiltinClientAdapter(
            client_id="antigravity",
            supported_roles=(
                "plan", "architect", "implement", "complex_coding",
                "review", "repair", "tests", "requirements",
            ),
            supports_session_resume=True,
            cost_tier="standard",
            adapter_stage="V1.3_TASK38_NATIVE_CLI",
            extra_meta={"leader_planner_model": "gemini-4-neon-high",
                        "fast_model": "gemini-4-hydrogen-medium"},
        ),
        "doubao": BuiltinClientAdapter(
            client_id="doubao",
            supported_roles=("test_authoring", "tests", "document_work", "implement", "repair"),
            supports_session_resume=False,
            cost_tier="economy",
            adapter_stage="V1.3_VERIFIED_CLI",
        ),
        "local": BuiltinClientAdapter(
            client_id="local",
            supported_roles=("requirements", "verify", "review", "summarize",
                             "analyze", "import_audit", "deterministic"),
            supports_session_resume=False,
            cost_tier="none",
            adapter_stage="V1.3_IN_PROCESS",
        ),
        "opencode": BuiltinClientAdapter(
            client_id="opencode",
            supported_roles=("implement", "tests", "repair"),
            supports_session_resume=False,
            cost_tier="economy",
            adapter_stage="TASK46_PLACEHOLDER_QUOTA_BLOCKED",
        ),
        "workbuddy": BuiltinClientAdapter(
            client_id="workbuddy",
            supported_roles=("implement", "tests", "review"),
            supports_session_resume=False,
            cost_tier="UNKNOWN",
            adapter_stage="TASK46_PLACEHOLDER_MANUAL_REQUIRED",
        ),
        "codex": BuiltinClientAdapter(
            client_id="codex",
            supported_roles=(),
            supports_session_resume=False,
            cost_tier="FORBIDDEN",
            adapter_stage="POLICY_FORBIDDEN",
        ),
    }


def register_external_adapter(adapter: ClientAdapterContract) -> None:
    """Register or override a TASK46 external client adapter at runtime."""
    cid = str(getattr(adapter, "client_id", "") or "").strip().lower()
    if not cid:
        raise ValueError("adapter.client_id is required")
    if cid == "codex":
        raise ValueError("codex is forbidden by security policy")
    _EXTERNAL_ADAPTERS[cid] = adapter


def unregister_external_adapter(client_id: str) -> None:
    _EXTERNAL_ADAPTERS.pop(str(client_id).strip().lower(), None)


def get_adapter(client_id: str) -> ClientAdapterContract | None:
    cid = str(client_id or "").strip().lower()
    if cid in _EXTERNAL_ADAPTERS:
        return _EXTERNAL_ADAPTERS[cid]
    return _default_adapters().get(cid)


def list_client_capabilities(*, include_models: bool = True) -> dict[str, Any]:
    """Return read-only capabilities across all built-in and TASK46 adapters."""
    merged = _default_adapters()
    merged.update(_EXTERNAL_ADAPTERS)
    clients = {cid: adapter.capabilities() for cid, adapter in sorted(merged.items())}
    models_info = routing.available_models() if include_models else {"status": "SKIPPED", "models": []}
    return {
        "schema": "agenthub.controller.client-capabilities/1",
        "clients": clients,
        "antigravity_models": models_info,
        "task46_extension_api": "personal.controller.client_adapters.register_external_adapter",
    }
