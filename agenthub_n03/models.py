# -*- coding: utf-8 -*-
"""Serialisable models for the N03 wizard.

The four readiness facts are intentionally separate.  A single "ready" badge
would hide the exact gaps the wizard exists to expose:

* ``installed``          — a real executable entry was resolved and exists;
* ``auth_state``         — a credential *source* is present (never verified);
* ``capability_declared``— the client/help output declares the capability;
* ``execution_verified`` — a separately approved real run produced evidence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .util import redact_path, utc_now, version_tuple


@dataclass
class ExecutableCandidate:
    command: str
    source_path: str
    source_kind: str                 # exe | cmd | ps1 | pathext | app
    entry_path: str = ""
    entry_kind: str = "unknown"      # exe | script | unknown
    interpreter_path: str = ""
    package_root: str = ""
    package_version: str = ""
    exists: bool = False
    broken: bool = False
    broken_reason: str = ""
    sha256: str = ""
    mtime: float = 0.0
    path_index: int = 0
    version: str = ""
    version_source: str = ""
    probe_attempted: bool = False
    probe_ok: bool = False

    @property
    def identity(self) -> str:
        return (self.entry_path or self.source_path).lower()

    @property
    def version_key(self) -> tuple:
        return version_tuple(self.version or self.package_version)

    @property
    def stability_score(self) -> int:
        """Prefer stable install locations over sandbox/temp copies."""
        text = str(self.entry_path or self.source_path).lower()
        score = 0
        for marker, penalty in (
            ("sandbox_runtime", -4),
            ("\\temp\\", -3),
            ("\\windows\\temp", -3),
            ("\\appdata\\local\\temp", -3),
            ("\\program files", 1),
            ("\\npm-global", 1),
            ("\\node_modules", 1),
        ):
            if marker in text:
                score += penalty
        return score

    def sort_key(self) -> tuple:
        # Version first, then stability, then mtime, then PATH order.
        return (self.version_key, self.stability_score, round(self.mtime, 3),
                -self.path_index, len(self.entry_path or self.source_path))

    def to_dict(self) -> dict:
        return {
            "command": self.command,
            "source_path": redact_path(self.source_path),
            "source_kind": self.source_kind,
            "entry_path": redact_path(self.entry_path),
            "entry_kind": self.entry_kind,
            "interpreter_path": redact_path(self.interpreter_path),
            "package_root": redact_path(self.package_root),
            "package_version": self.package_version,
            "exists": self.exists,
            "broken": self.broken,
            "broken_reason": self.broken_reason,
            "sha256": self.sha256,
            "mtime": self.mtime,
            "path_index": self.path_index,
            "version": self.version,
            "version_source": self.version_source,
            "probe_attempted": self.probe_attempted,
            "probe_ok": self.probe_ok,
        }


@dataclass
class ClientRecord:
    key: str
    display_name: str
    family: str
    kind: str                        # external | local | manual
    roles: list = field(default_factory=list)
    commands: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    selected: Any = None
    installed: bool = False
    version: str = ""
    version_source: str = ""
    selection_reason: str = ""
    shim_status: str = "NOT_FOUND"
    duplicates: list = field(default_factory=list)
    provider: dict = field(default_factory=dict)
    auth_state: str = "UNKNOWN"
    auth_evidence: list = field(default_factory=list)
    capability_declared: dict = field(default_factory=dict)
    capability_state: str = "UNKNOWN"
    execution_verified: bool = False
    execution_evidence: list = field(default_factory=list)
    gates: dict = field(default_factory=dict)
    model_catalog: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    generated_at: str = field(default_factory=utc_now)

    @property
    def installed_and_usable(self) -> bool:
        return bool(self.installed and self.selected and not getattr(self.selected, "broken", True))

    @property
    def readiness_level(self) -> str:
        if self.key == "local":
            return "LOCAL_AVAILABLE"
        if not self.installed:
            return "NOT_INSTALLED"
        if self.execution_verified:
            return "EXECUTION_VERIFIED"
        if self.capability_state == "DECLARED":
            return "CAPABILITY_DECLARED"
        if self.auth_state in {"PRESENT_UNVERIFIED", "NOT_REQUIRED"}:
            return "CREDENTIAL_PRESENT"
        return "INSTALLED_ONLY"

    def to_dict(self) -> dict:
        return {
            "schema": "agenthub.n03.client/1",
            "key": self.key,
            "display_name": self.display_name,
            "family": self.family,
            "kind": self.kind,
            "roles": list(self.roles),
            "commands": list(self.commands),
            "installed": self.installed,
            "version": self.version,
            "version_source": self.version_source,
            "selection_reason": self.selection_reason,
            "shim_status": self.shim_status,
            "selected": self.selected.to_dict() if self.selected else None,
            "selected_entry_path_raw": self.selected.entry_path if self.selected else "",
            "selected_entry_kind": self.selected.entry_kind if self.selected else "",
            "selected_interpreter_raw": self.selected.interpreter_path if self.selected else "",
            "candidates": [item.to_dict() if hasattr(item, "to_dict") else item
                           for item in self.candidates],
            "duplicates": list(self.duplicates),
            "provider": dict(self.provider),
            "auth_state": self.auth_state,
            "auth_evidence": list(self.auth_evidence),
            "capability_declared": dict(self.capability_declared),
            "capability_state": self.capability_state,
            "execution_verified": bool(self.execution_verified),
            "execution_evidence": list(self.execution_evidence),
            "readiness_level": self.readiness_level,
            "gates": dict(self.gates),
            "model_catalog": dict(self.model_catalog),
            "warnings": list(self.warnings),
            "notes": list(self.notes),
            "generated_at": self.generated_at,
        }
