# -*- coding: utf-8 -*-
"""Build one ``ClientRecord`` per supported client from the catalog."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import credentials
from .discovery import discover_command, probe_version
from .models import ClientRecord, ExecutableCandidate
from .util import redact_path, sha256_file, utc_now

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "config" / "clients.n03.json"


def load_catalog(path: Path | None = None) -> dict:
    document = json.loads(Path(path or CATALOG_PATH).read_text(encoding="utf-8-sig"))
    if document.get("schema") != "agenthub.n03.client-catalog/1":
        raise ValueError("unexpected catalog schema")
    return document


def _app_candidates(entry: dict) -> list:
    found = []
    for raw in entry.get("app_paths") or []:
        text = str(raw)
        for key in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "ProgramFiles",
                    "ProgramFiles(x86)", "ProgramW6432"):
            text = text.replace("%" + key + "%", os.environ.get(key, ""))
        path = Path(text)
        if path.is_file():
            found.append(path)
    return found


def app_candidate(entry: dict, *, probe: bool = False,
                  timeout: float = 20.0) -> ExecutableCandidate | None:
    """Resolve the installed executable when the PATH entry is a broken shim.

    A shim on PATH is only a hint.  When it resolves to a missing target, the
    vendor install path is the real entry and must not be reported as
    "not installed".  The probe is ``--version`` only.
    """
    apps = _app_candidates(entry)
    if not apps:
        return None
    path = sorted(apps, key=lambda item: str(item).lower())[0]
    command = next((str(item) for item in (entry.get("commands") or [])
                    if str(item).strip()), str(entry.get("key") or ""))
    candidate = ExecutableCandidate(
        command=command, source_path=str(path), source_kind="app", path_index=0)
    candidate.entry_path = str(path)
    candidate.entry_kind = "exe"
    candidate.exists = True
    try:
        candidate.sha256 = sha256_file(path)
        candidate.mtime = path.stat().st_mtime
    except OSError:
        candidate.exists = False
        candidate.broken = True
        candidate.broken_reason = "TARGET_UNREADABLE"
        return candidate
    if probe:
        result = probe_version(candidate, timeout=timeout)
        candidate.probe_attempted = True
        candidate.probe_ok = bool(result.get("ok"))
        if result.get("version"):
            candidate.version = result["version"]
            candidate.version_source = "probe"
    return candidate


def _capability_state(entry: dict) -> tuple:
    declared = dict(entry.get("capabilities_declared") or {})
    states = {name: str((value or {}).get("state") or "UNKNOWN")
              for name, value in declared.items()}
    if states.get("file_write") == "ADVERTISED_NOT_VERIFIED":
        return "PARTIAL", declared
    if entry.get("kind") == "manual":
        return "MANUAL", declared
    if entry.get("kind") == "local":
        return "AVAILABLE", declared
    if any(state == "DECLARED" for state in states.values()):
        return "DECLARED", declared
    return "UNKNOWN", declared


def _gates(entry: dict, provider: dict, installed: bool) -> dict:
    key = entry["key"]
    common = {
        "autostart": "BLOCKED_APPROVAL_REQUIRED",
        "real_model_request": "APPROVAL_REQUIRED",
        "global_config_write": "FORBIDDEN",
        "credential_storage": "LOCAL_ONLY",
    }
    if key == "local":
        return {**common, "autostart": "OPEN_LOCAL_DETERMINISTIC",
                "real_model_request": "NOT_APPLICABLE", "file_write": "OPEN_LOCAL",
                "credential": "NOT_REQUIRED"}
    if key == "deepseek":
        gate = "OPEN" if provider.get("state") == "PRESENT_UNVERIFIED" else "CLOSED"
        return {**common, "credential": gate, "file_write": "DECLARED_NOT_VERIFIED"}
    if key == "claude-code":
        return {**common, "credential": provider.get("state", "MISSING"),
                "file_write": "DECLARED_NOT_VERIFIED"}
    if key == "codex":
        billing = provider.get("billing")
        return {**common,
                "credential": provider.get("state", "MISSING"),
                "file_write": "DECLARED_NOT_VERIFIED",
                "billing": "UNKNOWN_BLOCKED" if billing == "unknown" else "KNOWN_" + str(billing).upper(),
                "autostart": "BLOCKED_BILLING_UNKNOWN" if billing == "unknown"
                else "BLOCKED_APPROVAL_REQUIRED"}
    if key == "doubao":
        return {**common,
                "autostart": "BLOCKED_UNVERIFIED",
                "file_write": "CLOSED_UNVERIFIED",
                "credential": "APP_LOGIN_UNVERIFIED" if installed else "MISSING"}
    if key == "workbuddy":
        return {**common, "autostart": "MANUAL_ONLY", "file_write": "MANUAL_ONLY",
                "credential": "MANUAL_ONLY"}
    if key == "workbuddy-intl":
        # A separate region and a separate credit pool. Manual handoff is offered
        # (it spends nothing); autostart and free-model routing stay closed until
        # the international sign-in and the credit state are measured.
        return {**common, "autostart": "MANUAL_ONLY",
                "file_write": "MANUAL_ONLY", "credential": "MANUAL_ONLY",
                "quota": "UNVERIFIED_BLOCKED",
                "free_candidates": "BLOCKED_UNTIL_MEASURED", "region": "INTL"}
    if key == "opencode":
        return {**common, "autostart": "BLOCKED_COOLDOWN",
                "file_write": "DECLARED_NOT_VERIFIED",
                "credential": provider.get("state", "MISSING")}
    return common


def _duplicate_warnings(discovery: dict, selected) -> list:
    warnings = []
    duplicates = discovery.get("duplicates") or []
    for item in duplicates:
        versions = item.get("versions") or []
        if len(versions) > 1:
            warnings.append({
                "code": "OLDER_DUPLICATE_PRESENT",
                "severity": "WARNING",
                "detail": "multiple versions: %s; selected %s" % (", ".join(versions),
                                                                  selected.version if selected else "none"),
                "sources": [item.get("package_roots")],
            })
    return warnings


def _record_for(entry: dict, discovery: dict, provider: dict, *, probe: bool,
                command_cache: dict, timeout: float = 20.0) -> ClientRecord:
    key = entry["key"]
    roles = list(entry.get("roles") or [])
    capability_state, capability_map = _capability_state(entry)
    record = ClientRecord(
        key=key,
        display_name=entry["display_name"],
        family=entry["family"],
        kind=entry["kind"],
        roles=roles,
        commands=list(entry.get("commands") or []),
        candidates=list(discovery.get("candidates") or []),
        selected=discovery.get("selected"),
        installed=bool(discovery.get("selected")),
        version=getattr(discovery.get("selected"), "version", "") if discovery.get("selected") else "",
        version_source=getattr(discovery.get("selected"), "version_source", "")
        if discovery.get("selected") else "",
        selection_reason=str(discovery.get("selection_reason") or ""),
        shim_status=str(discovery.get("shim_status") or "NOT_FOUND"),
        duplicates=list(discovery.get("duplicates") or []),
        provider=dict(provider),
        auth_state=str(provider.get("state") or "UNKNOWN"),
        auth_evidence=[
            {"name": "provider", "value": provider.get("provider_type")},
            {"name": "values_read", "value": False},
        ],
        capability_declared=capability_map,
        capability_state=capability_state,
        execution_verified=False,
        execution_evidence=[],
        model_catalog=dict(entry.get("model_catalog") or {}),
        generated_at=utc_now(),
    )
    apps = _app_candidates(entry)
    if not record.selected:
        resolved = app_candidate(entry, probe=probe, timeout=timeout)
        if resolved is not None and resolved.exists and not resolved.broken:
            record.selected = resolved
            record.installed = True
            record.version = resolved.version
            record.version_source = resolved.version_source or "install_path"
            record.selection_reason = "APP_ENTRY_RESOLVED"
            record.candidates.insert(0, resolved.to_dict())
            record.notes.append(
                "PATH entry unusable; resolved the installed executable at %s."
                % redact_path(resolved.entry_path))
        elif apps:
            record.installed = True
            record.selection_reason = "APP_PRESENT_CLI_UNUSABLE"
            record.notes.append("Application present at %s; CLI entry is not usable."
                                % redact_path(str(apps[0])))
    if discovery.get("shim_status") == "BROKEN":
        record.warnings.append({
            "code": "BROKEN_SHIM_PRESENT",
            "severity": "ERROR",
            "detail": "a PATH shim points to a missing target; it was not selected",
        })
    for item in _duplicate_warnings(discovery, record.selected):
        record.warnings.append(item)
    selected = record.selected
    if selected and getattr(selected, "probe_attempted", False) and not getattr(selected, "probe_ok", False):
        record.warnings.append({
            "code": "VERSION_PROBE_FAILED",
            "severity": "ERROR",
            "detail": "the selected executable exists but --version failed",
        })
    if selected and "sandbox_runtime" in str(getattr(selected, "entry_path", "")).lower():
        record.warnings.append({
            "code": "SELECTED_FROM_SANDBOX_RUNTIME",
            "severity": "WARNING",
            "detail": "the only usable entry is inside a temporary sandbox runtime",
        })
    record.gates = _gates(entry, provider, record.installed)
    if key == "deepseek" and provider.get("state") != "PRESENT_UNVERIFIED":
        record.warnings.append({
            "code": "DEEPSEEK_CREDENTIAL_MISSING",
            "severity": "ERROR",
            "detail": "missing: %s" % ", ".join(provider.get("missing") or []),
            "fix": "python -m agenthub_n03 credentials show --client deepseek",
        })
    if key == "codex" and provider.get("billing") == "unknown":
        record.warnings.append({
            "code": "CODEX_BILLING_UNKNOWN",
            "severity": "ERROR",
            "detail": "third-party billing source is unknown; Codex is not auto-started",
        })
    if key == "doubao":
        record.warnings.append({
            "code": "DOUBAO_FILE_WRITE_UNVERIFIED",
            "severity": "WARNING",
            "detail": "file write is advertised but not verified; the gate remains closed",
        })
    if key == "workbuddy":
        record.notes.append("Manual handoff only; the wizard will not start it.")
    if key == "workbuddy-intl":
        record.warnings.append({
            "code": "WORKBUDDY_INTL_QUOTA_UNVERIFIED",
            "severity": "WARNING",
            "detail": ("free credits are documented but not measured; free-model routing "
                       "and autostart stay closed until the acceptance run"),
        })
        record.notes.append("Manual handoff only; no model request is sent by AgentHub.")
    if key == "opencode":
        record.notes.append("K03 dispatch tier is COOLDOWN; no auto-spend.")
    return record


def scan(*, probe: bool = False, catalog_path: Path | None = None,
         timeout: float = 20.0) -> dict:
    catalog = load_catalog(catalog_path)
    command_cache = {}
    records = []
    for entry in catalog["clients"]:
        key = entry["key"]
        if entry["kind"] == "local":
            discovery = {"candidates": [], "selected": None, "duplicates": [],
                         "shim_status": "NOT_FOUND", "selection_reason": "NOT_REQUIRED"}
            provider = credentials.local_provider()
            record = _record_for(entry, discovery, provider, probe=False,
                                 command_cache=command_cache, timeout=timeout)
            record.installed = True
            record.version = "N03_LOCAL"
            record.version_source = "builtin"
            records.append(record)
            continue
        commands = [str(item) for item in (entry.get("commands") or []) if str(item).strip()]
        discovery = None
        for command in commands:
            if command not in command_cache:
                command_cache[command] = discover_command(command, probe=probe, timeout=timeout)
            item = command_cache[command]
            if discovery is None:
                discovery = item
                continue
            left = discovery.get("selected")
            right = item.get("selected")
            if right and (not left or right.sort_key() > left.sort_key()):
                merged_duplicates = list(discovery.get("duplicates") or [])
                merged_duplicates.extend(item.get("duplicates") or [])
                item["duplicates"] = merged_duplicates
                discovery = item
            else:
                discovery["duplicates"] = list(discovery.get("duplicates") or []) + list(
                    item.get("duplicates") or [])
        if discovery is None:
            discovery = {"candidates": [], "selected": None, "duplicates": [],
                         "shim_status": "NOT_FOUND", "selection_reason": "NO_COMMAND"}
        provider = credentials.diagnose(key)
        if key == "deepseek":
            # DeepSeek shares the Claude Code executable but has its own credential gate.
            provider = credentials.deepseek_credential()
        record = _record_for(entry, discovery, provider, probe=probe,
                             command_cache=command_cache, timeout=timeout)
        records.append(record)
    return {
        "schema": "agenthub.n03.scan/1",
        "catalog_version": catalog.get("version"),
        "generated_at": utc_now(),
        "model_requests": 0,
        "probe_performed": bool(probe),
        "clients": [record.to_dict() for record in records],
        "mode_matrix": catalog.get("mode_matrix"),
    }


def record_index(document: dict) -> dict:
    return {item["key"]: item for item in document.get("clients") or []}


def select_client(document: dict, mode: str, task: str = "text") -> dict:
    """Recommend one client for a mode/task without any model request."""
    index = record_index(document)
    catalog = load_catalog()
    if mode == "leader":
        order = catalog["mode_matrix"]["leader_only"]
    elif mode == "worker":
        order = catalog["mode_matrix"]["worker_only"]
    elif mode == "both":
        order = catalog["mode_matrix"]["both"]
    elif mode == "manual":
        order = catalog["mode_matrix"]["manual"]
    else:
        raise ValueError("unknown mode: %s" % mode)
    required = {"text": ("text",), "file_write": ("text", "file_write"),
                "review": ("text", "structured_output")}.get(task, ("text",))
    rejected = []
    for key in order:
        item = index.get(key)
        if not item:
            rejected.append({"client": key, "reason": "NOT_IN_CATALOG"})
            continue
        if not item.get("installed"):
            rejected.append({"client": key, "reason": "NOT_INSTALLED"})
            continue
        if key == "doubao":
            rejected.append({"client": key, "reason": "FILE_WRITE_GATE_CLOSED"
                            if task == "file_write" else "NO_VERIFIED_HEADLESS_CLI"})
            continue
        if key != "local" and item.get("auth_state") == "MISSING" and key != "workbuddy":
            rejected.append({"client": key, "reason": "CREDENTIAL_MISSING"})
            continue
        if mode == "manual" and key == "workbuddy":
            return {
                "schema": "agenthub.n03.recommendation/1",
                "mode": mode,
                "task": task,
                "selected": key,
                "display_name": item.get("display_name"),
                "requires_approval": False,
                "gates": item.get("gates"),
                "rejected": rejected,
                "model_requests": 0,
                "reason": "MANUAL_HANDOFF",
            }
        if key != "local" and item.get("shim_status") == "BROKEN" and not item.get("selected"):
            rejected.append({"client": key, "reason": "CLI_UNUSABLE"})
            continue
        caps = item.get("capability_declared") or {}
        for cap in required:
            state = str((caps.get(cap) or {}).get("state") or "UNKNOWN")
            if cap == "file_write" and key == "doubao":
                rejected.append({"client": key, "reason": "FILE_WRITE_GATE_CLOSED"})
                break
            if state not in {"DECLARED", "AVAILABLE"}:
                rejected.append({"client": key, "reason": "CAPABILITY_%s_%s" % (cap.upper(), state)})
                break
        else:
            gates = item.get("gates") or {}
            if key == "codex" and gates.get("billing") == "UNKNOWN_BLOCKED":
                rejected.append({"client": key, "reason": "CODEX_BILLING_UNKNOWN"})
                continue
            if key == "workbuddy" and mode != "manual":
                rejected.append({"client": key, "reason": "MANUAL_ONLY"})
                continue
            if key == "opencode":
                rejected.append({"client": key, "reason": "K03_COOLDOWN"})
                continue
            if key == "deepseek" and item.get("auth_state") != "PRESENT_UNVERIFIED":
                rejected.append({"client": key, "reason": "CREDENTIAL_MISSING"})
                continue
            return {
                "schema": "agenthub.n03.recommendation/1",
                "mode": mode,
                "task": task,
                "selected": key,
                "display_name": item.get("display_name"),
                "requires_approval": key != "local",
                "auth_unverified": item.get("auth_state") != "PRESENT_UNVERIFIED",
                "gates": gates,
                "rejected": rejected,
                "model_requests": 0,
                "reason": "FIRST_ELIGIBLE_IN_MODE_MATRIX",
            }
    return {
        "schema": "agenthub.n03.recommendation/1",
        "mode": mode,
        "task": task,
        "selected": None,
        "requires_approval": True,
        "gates": {},
        "rejected": rejected,
        "model_requests": 0,
        "reason": "NO_ELIGIBLE_CLIENT",
        "manual_action": "WorkBuddy manual handoff or configure a missing credential",
    }
