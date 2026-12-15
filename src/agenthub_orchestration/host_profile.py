"""Host profiles: the only place a TEST_ONLY dispatch tier may be selected.

The product entry point always constructs :class:`ProductHostProfile`.  The E03
acceptance launcher constructs :class:`SyntheticHostProfile` from a sealed
manifest inside an external test data root.  The choice is a process
construction argument; it is not an MCP request field, a stdio argument, or an
environment toggle read by the product entry point.

A synthetic profile deliberately publishes *discovery-only* bindings:

* ``discoverable = YES`` so a test dispatch can select exactly one service;
* ``selectable/executable/execution_verified = NO`` so the same snapshot can
  never pass the production resource gate, even if the TEST_ONLY flag is lost.

The manifest is validated against the resolved test data root and the case
workspace; it may only register Python stub workers that live in that
workspace.  Credential-shaped fields are rejected outright.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from agenthub_model_router import resource_binding as rb

E03_SCHEMA = "agenthub.e03.synthetic-host/1"
SERVICE_PREFIX = "synthetic."
MAX_SERVICES = 8
MAX_STUB_BYTES = 1024 * 1024


class HostProfileError(RuntimeError):
    """A host profile that must be refused before serving a single request."""

    def __init__(self, code: str, detail: str):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail

    def payload(self) -> dict:
        return {"ok": False, "tier": "TEST_ONLY", "code": self.code,
                "detail": self.detail}


def _norm(path: Path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def _inside(root: Path, target: Path) -> bool:
    try:
        Path(target).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def _text(value, name: str, *, limit: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise HostProfileError("E03_MANIFEST_INVALID", f"{name} must be a trimmed non-empty string")
    if len(value) > limit or any(ch in value for ch in ("/", "\\", "\x00", "\n", "\r")):
        raise HostProfileError("E03_MANIFEST_INVALID", f"{name} is not a bounded identifier")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class SyntheticService:
    provider: str
    model: str
    service_id: str
    script: Path
    script_sha256: str


class ProductHostProfile:
    """The production profile: real bindings, real resource gate."""

    tier = "PRODUCTION"
    test_owner_admission = False

    def test_only(self, provider: str) -> bool:
        # Keep the historical module-level port patchable (tests/b02_stdio_host).
        from . import mcp_runtime

        return bool(mcp_runtime.host_test_only(provider))

    def bindings(self) -> dict:
        from . import mcp_runtime

        return mcp_runtime.host_bindings()

    def describe(self) -> dict:
        return {"tier": self.tier, "synthetic": False}


class SyntheticHostProfile:
    """An isolated TEST_ONLY profile backed by one sealed manifest."""

    tier = "TEST_ONLY"
    test_owner_admission = True

    def __init__(self, services: tuple[SyntheticService, ...], *, project: Path,
                 data_root: Path, workspace: Path, manifest: Path):
        self.services = services
        self.project = Path(project).resolve()
        self.data_root = Path(data_root).resolve()
        self.workspace = Path(workspace).resolve()
        self.manifest = Path(manifest).resolve()
        self._by_provider = {item.provider: item for item in services}
        self._snapshot = self._build_bindings()

    # ------------------------------------------------------------- loading
    @classmethod
    def load(cls, manifest_path: Path, *, data_root: Path) -> "SyntheticHostProfile":
        path = Path(manifest_path).resolve()
        if not path.is_file():
            raise HostProfileError("E03_PROFILE_MISSING", f"manifest not found: {path}")
        if path.stat().st_size > 256 * 1024:
            raise HostProfileError("E03_MANIFEST_INVALID", "manifest exceeds 256 KiB")
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise HostProfileError("E03_MANIFEST_INVALID", f"cannot parse manifest: {exc}")
        if not isinstance(document, dict):
            raise HostProfileError("E03_MANIFEST_INVALID", "manifest must be a JSON object")

        allowed = {"schema", "tier", "synthetic", "created_at", "data_root",
                   "project", "services", "notes"}
        unknown = set(document) - allowed
        if unknown:
            raise HostProfileError(
                "E03_MANIFEST_INVALID",
                "unknown manifest fields (credentials are never accepted): %s" % sorted(unknown))
        if document.get("schema") != E03_SCHEMA:
            raise HostProfileError("E03_MANIFEST_INVALID", f"schema must be {E03_SCHEMA!r}")
        if document.get("tier") != "TEST_ONLY" or document.get("synthetic") is not True:
            raise HostProfileError("E03_MANIFEST_INVALID",
                                   "manifest must declare tier=TEST_ONLY and synthetic=true")

        root = Path(data_root).resolve()
        declared_root = document.get("data_root")
        if (not isinstance(declared_root, str) or not Path(declared_root).is_absolute()
                or _norm(Path(declared_root)) != _norm(root)):
            raise HostProfileError("E03_DATA_ROOT_MISMATCH",
                                   "manifest data_root must be the absolute resolved test root")
        workspace = root.parent
        if not _inside(workspace, path):
            raise HostProfileError("E03_PROFILE_OUTSIDE_CASE",
                                   "manifest must live in the disposable case workspace")

        project = document.get("project")
        if not isinstance(project, str) or not Path(project).is_absolute() or not Path(project).is_dir():
            raise HostProfileError("E03_PROJECT_MISSING",
                                   "manifest project must be an absolute existing directory")
        project_path = Path(project).resolve()
        if not _inside(workspace, project_path) or _inside(root, project_path):
            raise HostProfileError("E03_PROJECT_OUTSIDE_CASE",
                                   "project must be inside the case workspace, outside the data root")

        raw_services = document.get("services")
        if not isinstance(raw_services, list) or not 1 <= len(raw_services) <= MAX_SERVICES:
            raise HostProfileError("E03_MANIFEST_INVALID",
                                   f"services must list 1..{MAX_SERVICES} entries")
        services: list[SyntheticService] = []
        seen_providers: set[str] = set()
        seen_services: set[str] = set()
        for index, item in enumerate(raw_services):
            if not isinstance(item, dict) or set(item) != {"provider", "model", "service_id", "worker"}:
                raise HostProfileError("E03_MANIFEST_INVALID",
                                       f"services[{index}] must contain exactly provider/model/service_id/worker")
            provider = _text(item["provider"], f"services[{index}].provider", limit=64)
            model = _text(item["model"], f"services[{index}].model", limit=128)
            service_id = _text(item["service_id"], f"services[{index}].service_id", limit=200)
            if not service_id.startswith(SERVICE_PREFIX):
                raise HostProfileError(
                    "E03_SERVICE_NOT_SYNTHETIC",
                    f"service_id must start with {SERVICE_PREFIX!r}: {service_id!r}")
            if provider in seen_providers or service_id in seen_services:
                raise HostProfileError("E03_MANIFEST_INVALID",
                                       f"duplicate provider or service_id at services[{index}]")
            worker = item["worker"]
            if (not isinstance(worker, dict)
                    or set(worker) != {"kind", "script", "sha256"}
                    or worker.get("kind") != "python_stub"):
                raise HostProfileError(
                    "E03_WORKER_NOT_SYNTHETIC",
                    f"services[{index}].worker must be a python_stub with kind/script/sha256")
            script_raw = str(worker.get("script") or "")
            script = Path(script_raw).resolve()
            if not script_raw or not Path(script_raw).is_absolute():
                raise HostProfileError("E03_WORKER_OUTSIDE_CASE",
                                       "worker script must be an absolute path inside the case workspace")
            if not _inside(workspace, script) or script.suffix.lower() != ".py":
                raise HostProfileError("E03_WORKER_OUTSIDE_CASE",
                                       f"worker script must be a .py file inside the case workspace: {script}")
            if not script.is_file() or script.stat().st_size > MAX_STUB_BYTES:
                raise HostProfileError("E03_WORKER_MISSING", f"worker script is missing or too large: {script}")
            digest = str(worker.get("sha256") or "").strip().lower()
            actual = _sha256(script)
            if digest != actual:
                raise HostProfileError("E03_WORKER_HASH_MISMATCH",
                                       f"worker script hash differs: {script}")
            seen_providers.add(provider)
            seen_services.add(service_id)
            services.append(SyntheticService(provider=provider, model=model,
                                             service_id=service_id, script=script,
                                             script_sha256=actual))
        return cls(tuple(services), project=project_path, data_root=root,
                   workspace=workspace, manifest=path)

    # ------------------------------------------------------------- profile
    def test_only(self, provider: str) -> bool:
        return provider in self._by_provider

    def service_for(self, provider: str) -> SyntheticService | None:
        return self._by_provider.get(provider)

    def bindings(self) -> dict:
        return copy.deepcopy(self._snapshot)

    def describe(self) -> dict:
        return {
            "tier": self.tier,
            "synthetic": True,
            "manifest": str(self.manifest),
            "data_root": str(self.data_root),
            "project": str(self.project),
            "services": [
                {"provider": item.provider, "model": item.model,
                 "service_id": item.service_id, "script_sha256": item.script_sha256}
                for item in self.services
            ],
        }

    # ------------------------------------------------------------ snapshot
    def _build_bindings(self) -> dict:
        return self.discovery_snapshot(self.services)

    @staticmethod
    def discovery_snapshot(services):
        rows = []
        for item in services:
            info = {
                "client_id": item.provider,
                "model_id": item.model,
                "service_id": item.service_id,
                "channel_id": "synthetic-channel." + item.provider,
                "channel_kind": "LOCAL",
                "model_family": "synthetic",
                "execution_scope": "TEST_ONLY",
                "auth_state": "TEST_ONLY",
                "quota_state": "TEST_ONLY",
                "synthetic": True,
                "provenance": "SYNTHETIC",
            }
            runtime = {
                "client_id": item.provider,
                "adapter_id": "synthetic.e03",
                "execution_form": "agent_runtime",
                "supports_agent_file_edit": True,
                "adapter_enabled": False,
                "adapter_real_mode": False,
                "registry_availability": "TEST_ONLY",
                "synthetic": True,
            }
            blocked = {
                "state": rb.NO, "ok": False,
                "reasons": ["TEST_ONLY_SYNTHETIC"],
                "blocked_by_previous": False,
            }
            levels = {
                "discoverable": {"state": rb.YES, "ok": True,
                                 "reasons": [], "blocked_by_previous": False},
                "selectable": dict(blocked),
                "executable": dict(blocked),
                "execution_verified": dict(blocked),
            }
            facts = {
                "available": False,
                "auto_executable": False,
                "verified": False,
                "evidenced": False,
                "quota_known": False,
                "budget_positive": False,
            }
            rows.append({
                "model_service": info,
                "agent_runtime": runtime,
                "binding_key": item.service_id,
                "levels": levels,
                "dispatch_facts": facts,
                "synthetic": True,
                "provenance": "SYNTHETIC",
            })
        return {"schema": rb.SCHEMA, "bindings": rows, "provenance": "SYNTHETIC"}