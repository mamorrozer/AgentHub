"""Operator setup wizard & bounded verification CLI for real Gemini / Codex workers.

Subcommands:
* ``doctor``       Read-only audit of Host Trust, DPAPI KeyProvider, OS isolation
                   backends, toolchain discovery/pins, unverified auth state, and quota.
* ``trust init``   Provision LOCAL_TRUSTED_OWNER Host Trust + DPAPI-sealed keys
                   inside ``<data_root>`` (requires real TTY unless test harness).
* ``pin-sync``     Discover local ``agy.exe`` / native ``codex.exe`` and write
                   SHA-256 pins into ``<data_root>/config/providers.local.json``.
* ``verify-plan``  Scaffold an isolated 1-launch verification project and emit
                   the exact operator runbook without calling any provider API.
* ``verify-run``   Execute one fail-closed, operator-confirmed bounded run and
                   write ``verification_report.json``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT), str(ROOT / "src"), str(ROOT / "adapters" / "client_integration" / "src"),
           str(ROOT / "adapters" / "antigravity" / "src"), str(ROOT / "client_integration" / "src"),
           str(ROOT / "antigravity" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from . import provider_verification as verification
from .host_trust import (  # noqa: E402
    BACKEND_ACKS,
    expected_acknowledgement,
    provision_local_owner_trust,
    verify_host_trust,
)
from .provider_config import (  # noqa: E402
    get_provider_override,
    is_valid_sha256,
    providers_local_path,
    save_provider_override,
)
from .storage import atomic_write_json, sha256_file, utc_now  # noqa: E402


HEADLESS_TOOL_GUARDRAIL = (
    "Use ONLY built-in read_file and write_to_file. "
    "Do NOT call any mcp_* tools, search tools, or run_command."
)


def _is_test_harness(args) -> bool:
    return bool(
        getattr(args, "test_harness", False)
        and os.environ.get("AGENTHUB_DATA_ROOT_MODE") == "test"
        and os.environ.get("AGENTHUB_TEST_DATA_ROOT")
    )


def _require_interactive_console(args, action: str) -> None:
    if _is_test_harness(args):
        return
    if not sys.stdin.isatty():
        raise PermissionError(
            f"TTY_REQUIRED: {action} must be run from an interactive local terminal"
        )


def _discover_antigravity_readonly() -> dict[str, Any]:
    pin = ""
    override = get_provider_override("antigravity-cli")
    if is_valid_sha256(override.get("executable_sha256")):
        pin = str(override["executable_sha256"]).strip().lower()
        pin_source = "providers.local.json"
    else:
        pin_source = "client_integration/configs/clients.json"
        try:
            clients = json.loads(
                (ROOT / "adapters" / "client_integration" / "configs" / "clients.json").read_text(encoding="utf-8")
            )
            pin = str((clients.get("antigravity-cli") or {}).get("executable_sha256") or "").strip().lower()
        except Exception:
            pin = ""
    exe = None
    actual_sha = None
    try:
        agy_src = ROOT / "antigravity" / "src"
        if str(agy_src) not in sys.path:
            sys.path.insert(0, str(agy_src))
        from antigravity_worker import discovery as agy_discovery
        found = agy_discovery.locate_agy_cli()
        if found is not None:
            exe = str(found)
            actual_sha = sha256_file(found).lower()
    except Exception:
        pass
    pin_ok = bool(exe and actual_sha and len(pin) == 64 and actual_sha == pin)
    return {
        "provider": "antigravity-cli",
        "installed": bool(exe),
        "executable": exe,
        "sha256": actual_sha,
        "pin_sha256": pin or None,
        "pin_source": pin_source,
        "pin_ok": pin_ok,
        "auth_state": "UNVERIFIED",
        "note": "agy.exe auth is only proven by a bounded authorized run; no live call made by doctor",
    }


def _discover_codex_readonly() -> dict[str, Any]:
    override = get_provider_override("codex")
    pin = str(override.get("executable_sha256") or "").strip().lower()
    pin_ok = False
    exe = None
    actual_sha = None
    # Do not run `codex login status` or inspect/copy any CLI credential state.
    login_info: dict[str, Any] = {"auth_status": "UNVERIFIED", "auth_method": "UNVERIFIED"}
    version = None
    try:
        from agenthub_ext import discovery as ext_discovery
        exe = ext_discovery.codex_executable()
        if exe and Path(exe).is_file():
            actual_sha = sha256_file(exe).lower()
            pin_ok = bool(is_valid_sha256(pin) and actual_sha == pin)
            ver = ext_discovery.run([exe, "--version"], timeout=10)
            lines = (ver.get("stdout") or "").strip().splitlines()
            version = lines[-1] if lines else None
    except Exception:
        pass
    return {
        "provider": "codex",
        "installed": bool(exe),
        "executable": exe,
        "version": version,
        "sha256": actual_sha,
        "pin_sha256": pin or None,
        "pin_source": "providers.local.json" if pin else "UNPINNED",
        "pin_ok": pin_ok,
        "auth_status": login_info.get("auth_status"),
        "auth_method": login_info.get("auth_method"),
    }


def _probe_backends() -> dict[str, Any]:
    out: dict[str, Any] = {}
    ci_src = ROOT / "adapters" / "client_integration" / "src"
    if not ci_src.is_dir():
        ci_src = ROOT / "client_integration" / "src"
    if str(ci_src) not in sys.path:
        sys.path.insert(0, str(ci_src))
    from client_integration import bootstrap  # noqa: F401
    if os.name == "nt":
        from launch_broker.backends.windows_job import WindowsJobBackend
        from launch_broker.backends.windows_restricted import WindowsRestrictedTokenBackend
        for cls in (WindowsJobBackend, WindowsRestrictedTokenBackend):
            cap = cls().probe()
            out[cap.backend_id] = cap.as_dict()
    else:
        from launch_broker.backends.posix import PosixProcessBackend
        cap = PosixProcessBackend().probe()
        out[cap.backend_id] = cap.as_dict()
    return out


def _codex_gate_for_project(policy_doc: dict, proj: Path) -> dict:
    """Evaluate the codex gate for the project that owns this policy file.

    A project-scoped ``worker_policy.json`` written by ``provider-setup
    authorize`` has no ``default_project``.  Substituting the literal
    ``agenthub`` made ``codex_gate`` raise ``ConfigError: unknown project`` and
    broke the first read-only ``ah_status`` call (D07-F01).  Resolve by the
    project directory name, then an explicit default, then a single-project
    policy; otherwise report PROJECT_UNKNOWN instead of guessing.
    """
    from agenthub_ext import config as ext_cfg
    projects = policy_doc.get("projects") or {}
    if proj.name in projects:
        worker_proj = proj.name
    elif policy_doc.get("default_project") in projects:
        worker_proj = str(policy_doc["default_project"])
    elif len(projects) == 1:
        worker_proj = next(iter(projects))
    else:
        worker_proj = None
    if worker_proj is None:
        return {"client": "codex", "enabled": False, "subscription_status": "unknown",
                "eligible": False, "reasons": ["PROJECT_UNKNOWN"], "config": {}}
    return ext_cfg.codex_gate(policy_doc, worker_proj)


def cmd_doctor(args) -> dict[str, Any]:
    trust = verify_host_trust()
    backends = _probe_backends()
    agy = _discover_antigravity_readonly()
    codex = _discover_codex_readonly()

    project_status: dict[str, Any] | None = None
    if args.project:
        proj = Path(args.project).resolve()
        policy_file = proj / ".agenthub_personal" / "worker_policy.json"
        if not policy_file.is_file():
            policy_file = ROOT / "config" / "worker_policy.json"
        policy_doc = json.loads(policy_file.read_text(encoding="utf-8"))
        codex_gate = _codex_gate_for_project(policy_doc, proj)
        budgets = {key: verification.budget(proj, key) for key in ("antigravity-cli", "codex")}
        project_status = {
            "project": str(proj),
            "policy_file": str(policy_file),
            "codex_gate": {
                "eligible": codex_gate["eligible"],
                "reasons": codex_gate["reasons"],
            },
            "budgets": budgets,
        }

    agy_probe_valid = False
    if agy["installed"] and agy["pin_ok"]:
        try:
            from l01 import runtime_probe
            agy_probe_valid = bool(
                runtime_probe.valid("antigravity", agy["executable"], expected_sha256=agy["sha256"])
            )
        except Exception:
            agy_probe_valid = False
    agy["runtime_probe_valid"] = agy_probe_valid

    next_steps: list[str] = []
    if not trust.get("ok"):
        next_steps.append(
            "Provision Host Trust: provider-setup.cmd trust init --profile local-owner "
            "--yes-ack LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX"
        )
    if agy["installed"] and not agy["pin_ok"]:
        next_steps.append("Sync Antigravity pin: provider-setup.cmd pin-sync --provider antigravity-cli")
    elif agy["installed"] and agy["pin_ok"] and not agy_probe_valid:
        next_steps.append("Record Antigravity runtime probe: provider-setup.cmd probe --provider antigravity-cli")
    if codex["installed"] and not codex["pin_ok"]:
        next_steps.append("Sync Codex pin: provider-setup.cmd pin-sync --provider codex")
    if codex["installed"] and codex["auth_status"] == "UNVERIFIED":
        next_steps.append("Codex authentication remains UNVERIFIED; validate it locally when you approve a bounded run")

    from . import trust_policy
    return {
        "schema": "agenthub.provider-doctor/1",
        "checked_at": utc_now(),
        "read_only": True,
        "host_trust": trust,
        "backends": backends,
        "providers": {
            "antigravity-cli": agy,
            "codex": codex,
        },
        "trust_roots": trust_policy.list_trust_roots(),
        "project": project_status,
        "local_overrides_path": str(providers_local_path()) if providers_local_path() else None,
        "next_steps": next_steps,
    }


def cmd_trust_init(args) -> dict[str, Any]:
    _require_interactive_console(args, "trust init")
    if args.profile != "local-owner":
        raise PermissionError(
            "PRODUCTION_KEY_PROVIDER_ABSENT: production-multi-principal requires an approved external KMS/HSM"
        )
    backend = args.backend or ("windows-job" if os.name == "nt" else "posix-process-group")
    ack = args.yes_ack or ""
    if not ack and sys.stdin.isatty() and not _is_test_harness(args):
        expected = expected_acknowledgement(backend)
        print(f"Host Trust will seal Ed25519 keys with local OS protection ({backend}).")
        print(f"Isolation claim: {expected} (NOT a filesystem/network security sandbox).")
        ack = input(f"Type {expected} to confirm> ").strip()
    providers = args.allow_provider or ["antigravity-cli", "codex"]
    return provision_local_owner_trust(
        backend=backend,
        allowed_providers=providers,
        acknowledgement=ack,
    )


def cmd_pin_sync(args) -> dict[str, Any]:
    _require_interactive_console(args, "pin-sync")
    target = args.provider
    updated: dict[str, Any] = {}
    if target in ("antigravity-cli", "all"):
        agy = _discover_antigravity_readonly()
        if agy["installed"] and agy["sha256"]:
            path = save_provider_override("antigravity-cli", {
                "executable": agy["executable"],
                "executable_sha256": agy["sha256"],
            })
            updated["antigravity-cli"] = {
                "executable": agy["executable"],
                "sha256": agy["sha256"],
                "saved_to": str(path),
            }
        else:
            updated["antigravity-cli"] = {"skipped": True, "reason": "AGY_CLI_NOT_INSTALLED"}
    if target in ("codex", "all"):
        codex = _discover_codex_readonly()
        if codex["installed"] and codex["sha256"]:
            path = save_provider_override("codex", {
                "executable": codex["executable"],
                "executable_sha256": codex["sha256"],
                "client_version": codex.get("version"),
            })
            updated["codex"] = {
                "executable": codex["executable"],
                "sha256": codex["sha256"],
                "version": codex.get("version"),
                "saved_to": str(path),
            }
        else:
            updated["codex"] = {"skipped": True, "reason": "CODEX_CLI_NOT_INSTALLED"}
    return {"schema": "agenthub.pin-sync/1", "updated": updated}


def cmd_probe(args) -> dict[str, Any]:
    _require_interactive_console(args, "probe")
    if args.provider == "antigravity-cli":
        info = _discover_antigravity_readonly()
        client_key = "antigravity"
    else:
        info = _discover_codex_readonly()
        client_key = "codex"
    if not info.get("installed") or not info.get("executable"):
        return {
            "schema": "agenthub.provider-probe/1",
            "ok": False,
            "code": "EXECUTABLE_NOT_FOUND",
            "provider": args.provider,
            "client": client_key,
            "model_requests": 0,
        }
    if not info.get("pin_ok"):
        return {
            "schema": "agenthub.provider-probe/1",
            "ok": False,
            "code": "OWNER_PIN_REQUIRED",
            "detail": "run pin-sync after verifying executable source",
            "provider": args.provider,
            "client": client_key,
            "executable": info.get("executable"),
            "model_requests": 0,
        }
    from l01 import runtime_probe
    doc = runtime_probe.probe(
        client_key,
        str(info["executable"]),
        approved_by=args.approved_by,
        expected_sha256=info.get("sha256"),
    )
    if not doc.get("ok"):
        return dict(doc, schema="agenthub.provider-probe/1", provider=args.provider)
    path = runtime_probe.record(doc)
    return {
        "schema": "agenthub.provider-probe/1",
        "ok": True,
        "provider": args.provider,
        "client": client_key,
        "executable": doc["executable"],
        "executable_sha256": doc["executable_sha256"],
        "version_parsed": doc.get("version_parsed"),
        "model_requests": 0,
        "path": str(path),
    }


def _catalog_models_for(provider: str, client_key: str) -> set[str]:
    quota_path = ROOT / "config" / "quota_policy.json"
    quota_doc = json.loads(quota_path.read_text(encoding="utf-8-sig"))
    catalog = quota_doc.get("model_catalog") or {}
    allowed: set[str] = set()
    for key in (provider, client_key):
        items = catalog.get(key)
        if isinstance(items, list):
            allowed.update(str(m).strip() for m in items if str(m).strip())
    return allowed


def cmd_project_authorize(args) -> dict[str, Any]:
    _require_interactive_console(args, "project-authorize")
    project = Path(args.project).resolve()
    if not project.is_dir():
        raise FileNotFoundError(f"project directory does not exist: {project}")
    grant_launches = int(args.grant_launches)
    if not 0 <= grant_launches <= 50:
        raise ValueError("grant_launches must be between 0 and 50")

    client_key = "antigravity" if args.provider == "antigravity-cli" else "codex"
    models = list(dict.fromkeys(str(m).strip() for m in (args.model or []) if str(m).strip()))
    if not models:
        raise ValueError("at least one --model is required")
    allowed_models = _catalog_models_for(args.provider, client_key)
    unknown = [m for m in models if m not in allowed_models]
    if unknown:
        raise ValueError(f"MODEL_NOT_IN_CATALOG: {unknown}")

    if client_key == "codex" and args.enable_verify_plan:
        if args.auth_mode not in ("chatgpt_oauth", "api_key", "third_party_provider"):
            raise ValueError("AUTH_MODE_REQUIRED: codex requires --auth-mode when enabling verify_plan")

    policy_dir = project / ".agenthub_personal"
    policy_dir.mkdir(parents=True, exist_ok=True)
    policy_path = policy_dir / "worker_policy.json"
    existing_doc: dict[str, Any] = {}
    if policy_path.is_file():
        loaded = json.loads(policy_path.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, dict):
            existing_doc = loaded
    projects_map = dict(existing_doc.get("projects") or {})
    proj_block = dict(projects_map.get(project.name) or {})
    proj_block["enabled"] = True
    client_block: dict[str, Any] = {
        "enabled": True,
        "auth_status": "logged_in",
        "subscription_status": "available",
        "models": models,
    }
    if client_key == "codex":
        client_block["reasoning_efforts"] = ["low", "medium", "high"]
    proj_block[client_key] = client_block
    projects_map[project.name] = proj_block
    existing_doc["projects"] = projects_map
    atomic_write_json(policy_path, existing_doc)

    budget_summary = None
    if grant_launches > 0:
        from personal import quota
        budget_summary = quota.grant(str(project), args.provider, "execute", grant_launches)

    if args.enable_verify_plan:
        plan_path = project / "verify_plan.json"
        if not plan_path.is_file():
            raise FileNotFoundError(f"VERIFICATION_PLAN_REQUIRED: missing {plan_path}")
        plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
        err = verification.binding_error(project, plan, args.provider, models[0])
        if err:
            raise ValueError(err)
        plan["budget_approval"] = "OWNER_APPROVED_SEPARATELY"
        atomic_write_json(plan_path, plan)

        worker_path = policy_dir / "workers" / f"{client_key}.json"
        if not worker_path.is_file():
            raise FileNotFoundError(f"missing worker profile: {worker_path}")
        worker_doc = json.loads(worker_path.read_text(encoding="utf-8-sig"))
        worker_doc["enabled"] = True
        worker_doc["real_mode"] = True
        worker_doc["real_preflight_approved"] = True
        worker_doc["execution_tier"] = "LOCAL_TRUSTED_OWNER"
        worker_doc["retry_policy"] = "FORBIDDEN"
        if client_key == "antigravity":
            worker_doc.setdefault("mode", "accept-edits")
            worker_doc.setdefault("output_format", "stream-json")
            worker_doc.setdefault("allow_file_tools", True)
        if client_key == "codex" and args.auth_mode:
            worker_doc["auth_mode"] = args.auth_mode
        atomic_write_json(worker_path, worker_doc)

    return {
        "schema": "agenthub.project-authorize/1",
        "ok": True,
        "project": str(project),
        "provider": args.provider,
        "models": models,
        "policy_path": str(policy_path),
        "granted_launches": grant_launches,
        "budget": budget_summary.get("budget") if isinstance(budget_summary, dict) else None,
        "verify_plan_enabled": bool(args.enable_verify_plan),
        "model_requests": 0,
        "live_call_made": False,
    }


def cmd_quickstart(args) -> dict[str, Any]:
    _require_interactive_console(args, "quickstart")
    provider = getattr(args, "provider", "antigravity-cli") or "antigravity-cli"
    trust = verify_host_trust()
    info = _discover_antigravity_readonly() if provider == "antigravity-cli" else _discover_codex_readonly()
    client_key = "antigravity" if provider == "antigravity-cli" else "codex"
    override = get_provider_override(provider)
    override_ok = bool(
        info.get("installed")
        and override.get("executable")
        and is_valid_sha256(override.get("executable_sha256"))
        and str(override.get("executable_sha256")).lower() == str(info.get("sha256") or "").lower()
    )
    from l01 import runtime_probe
    probe_valid = bool(
        info.get("installed")
        and info.get("pin_ok")
        and runtime_probe.valid(client_key, info.get("executable"), expected_sha256=info.get("sha256"))
    )

    pending: list[str] = []
    if not trust.get("ok"):
        pending.append("1. Provision LOCAL_TRUSTED_OWNER Host Trust (NOT a security sandbox)")
    if not info.get("pin_ok") or not override_ok:
        pending.append(f"2. Pin {provider} executable ({info.get('executable') or 'not found'})")
    if not probe_valid:
        pending.append(f"3. Record no-model runtime version probe for {provider}")

    if pending and not getattr(args, "yes", False) and not _is_test_harness(args):
        print("AgentHub quickstart will perform:", file=sys.stderr)
        for line in pending:
            print(f"  {line}", file=sys.stderr)
        ans = input("Proceed? (y/N): ").strip().lower()
        if ans not in ("y", "yes"):
            raise PermissionError("OWNER_ABORTED: quickstart cancelled by owner")

    steps_run: list[str] = []
    if not trust.get("ok"):
        backend = "windows-job" if os.name == "nt" else "posix-process-group"
        trust = provision_local_owner_trust(
            backend=backend,
            allowed_providers=["antigravity-cli", "codex"],
            acknowledgement=expected_acknowledgement(backend),
        )
        steps_run.append("trust_init")

    info = _discover_antigravity_readonly() if provider == "antigravity-cli" else _discover_codex_readonly()
    if not info.get("installed") or not info.get("executable") or not info.get("sha256"):
        return {
            "schema": "agenthub.provider-quickstart/1",
            "ok": False,
            "code": "EXECUTABLE_NOT_FOUND",
            "provider": provider,
            "steps_run": steps_run,
            "model_requests": 0,
        }
    override = get_provider_override(provider)
    override_ok = bool(
        override.get("executable")
        and is_valid_sha256(override.get("executable_sha256"))
        and str(override.get("executable_sha256")).lower() == str(info.get("sha256") or "").lower()
    )
    if not info.get("pin_ok") or not override_ok:
        save_provider_override(provider, {
            "executable": info["executable"],
            "executable_sha256": info["sha256"],
            **({"client_version": info.get("version")} if info.get("version") else {}),
        })
        steps_run.append("pin_sync")
        info = _discover_antigravity_readonly() if provider == "antigravity-cli" else _discover_codex_readonly()

    if not runtime_probe.valid(client_key, info.get("executable"), expected_sha256=info.get("sha256")):
        doc = runtime_probe.probe(
            client_key,
            str(info["executable"]),
            approved_by="owner",
            expected_sha256=info.get("sha256"),
        )
        if not doc.get("ok"):
            return dict(doc, schema="agenthub.provider-quickstart/1", provider=provider, steps_run=steps_run)
        runtime_probe.record(doc)
        steps_run.append("runtime_probe")

    return {
        "schema": "agenthub.provider-quickstart/1",
        "ok": True,
        "provider": provider,
        "steps_run": steps_run,
        "host_trust_ok": bool(trust.get("ok")),
        "pin_ok": bool(info.get("pin_ok")),
        "runtime_probe_valid": True,
        "model_requests": 0,
    }


def cmd_lease(args) -> dict[str, Any]:
    from . import owner_lease
    if args.lease_cmd == "status":
        return {"schema": "agenthub.owner-lease-status/1", "ok": True, "leases": owner_lease.list_leases()}
    _require_interactive_console(args, f"lease {args.lease_cmd}")
    if args.lease_cmd == "grant":
        lease = owner_lease.grant_lease(args.project, providers=[args.provider], hours=int(args.hours))
        return {"schema": "agenthub.owner-lease-grant/1", "ok": True, "lease": lease}
    if args.lease_cmd == "revoke":
        res = owner_lease.revoke_lease(args.project)
        return dict(res, schema="agenthub.owner-lease-revoke/1")
    raise ValueError(f"unknown lease subcommand: {args.lease_cmd}")


def cmd_trust_root(args) -> dict[str, Any]:
    from . import trust_policy
    sub = args.trust_root_cmd
    if sub == "list":
        return {
            "schema": "agenthub.trust-root-list/1",
            "ok": True,
            "read_only": True,
            "trust_roots": trust_policy.list_trust_roots(),
        }
    _require_interactive_console(args, f"trust-root {sub}")
    if sub == "add":
        providers = list(getattr(args, "provider", None) or ["antigravity-cli"])
        models = getattr(args, "auto_allow_model", None)
        rec = trust_policy.add_trust_root(
            args.dir,
            providers=providers,
            auto_allow_models=models,
            daily_auto_limit=int(getattr(args, "daily_limit", trust_policy.DEFAULT_DAILY_AUTO_LIMIT)),
            allow_tier0_readonly_review=not bool(getattr(args, "no_tier0", False)),
            allow_tier1_coding=not bool(getattr(args, "no_tier1", False)),
        )
        return {"schema": "agenthub.trust-root-add/1", "ok": True, "trust_root": rec}
    if sub == "remove":
        target = None if bool(getattr(args, "all", False)) else getattr(args, "dir", None)
        if not bool(getattr(args, "all", False)) and not target:
            raise ValueError("provide a directory path or --all")
        res = trust_policy.remove_trust_root(target)
        return dict(res, schema="agenthub.trust-root-remove/1")
    raise ValueError(f"unknown trust-root subcommand: {sub}")


def _resolve_project_inputs(project: Path, relpaths: list[str] | None) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for raw in relpaths or []:
        rel = str(raw or "").strip().replace("\\", "/")
        if not rel or Path(rel).is_absolute():
            raise ValueError(f"INPUT_INVALID: input must be relative to project: {raw!r}")
        target = (project / rel).resolve()
        try:
            target.relative_to(project)
        except ValueError as exc:
            raise ValueError(f"INPUT_INVALID: input escapes project root: {raw!r}") from exc
        if not target.is_file():
            raise FileNotFoundError(f"input file does not exist: {target}")
        entries.append({
            "path": rel,
            "source_relpath": rel,
            "sha256": sha256_file(target),
        })
    return entries


def _resolve_prompt_text(args) -> str:
    """Resolve prompt from --prompt, --prompt-file, or --prompt-stdin."""
    inline = getattr(args, "prompt", None)
    prompt_file = getattr(args, "prompt_file", None)
    prompt_stdin = bool(getattr(args, "prompt_stdin", False))
    chosen = int(inline is not None) + int(prompt_file is not None) + int(prompt_stdin)
    if chosen == 0:
        raise ValueError("INPUT_INVALID: provide one of --prompt, --prompt-file, or --prompt-stdin")
    if chosen > 1:
        raise ValueError("INPUT_INVALID: --prompt, --prompt-file, and --prompt-stdin are mutually exclusive")
    if prompt_file is not None:
        fpath = Path(str(prompt_file)).expanduser().resolve()
        if fpath.is_dir() or not fpath.is_file():
            raise FileNotFoundError(f"prompt file does not exist: {fpath}")
        text = fpath.read_text(encoding="utf-8-sig")
    elif prompt_stdin:
        text = sys.stdin.read()
    else:
        text = str(inline)
    if not text.strip():
        raise ValueError("INPUT_INVALID: prompt must not be empty")
    return text


def _ensure_headless_guardrail(prompt_text: str, *, review_artifact: str | None = None) -> str:
    text = str(prompt_text or "").strip()
    low = text.lower()
    if "mcp_*" not in low and "built-in read_file" not in low:
        text = f"{HEADLESS_TOOL_GUARDRAIL}\n\n{text}"
    if review_artifact and review_artifact not in text:
        text = f"{text}\n\nWrite your final review report to `{review_artifact}`."
    return text


def _resolve_review_prompt_text(
    args,
    *,
    target_files: list[str],
    review_artifact: str,
) -> str:
    prompt_file = getattr(args, "review_prompt_file", None)
    if prompt_file is not None:
        fpath = Path(str(prompt_file)).expanduser().resolve()
        if fpath.is_dir() or not fpath.is_file():
            raise FileNotFoundError(f"review prompt file does not exist: {fpath}")
        text = fpath.read_text(encoding="utf-8-sig")
        if not text.strip():
            raise ValueError("INPUT_INVALID: review prompt file must not be empty")
        out = _ensure_headless_guardrail(text, review_artifact=review_artifact)
    elif getattr(args, "review_only", False) and (
        getattr(args, "prompt", None) is not None
        or getattr(args, "prompt_file", None) is not None
        or getattr(args, "prompt_stdin", False)
    ):
        out = _ensure_headless_guardrail(
            _resolve_prompt_text(args),
            review_artifact=review_artifact,
        )
    else:
        targets = ", ".join(target_files) if target_files else "the staged inputs"
        default_prompt = (
            f"Conduct an independent senior engineering review of {targets} "
            f"against the staged task requirements. Write numbered High/Medium/Low findings to {review_artifact}."
        )
        out = _ensure_headless_guardrail(default_prompt, review_artifact=review_artifact)

    focus = getattr(args, "review_focus", None)
    if isinstance(focus, str) and focus.strip():
        out = f"{out}\n\nReview focus: {focus.strip()}"
    return out


def _check_run_prerequisites(provider: str, model: str, client_key: str) -> tuple[bool, dict[str, Any]]:
    from l01 import runtime_probe

    allowed_models = _catalog_models_for(provider, client_key)
    if model not in allowed_models:
        raise ValueError(f"MODEL_NOT_IN_CATALOG: {model}")

    trust = verify_host_trust(provider=provider)
    info = _discover_antigravity_readonly() if provider == "antigravity-cli" else _discover_codex_readonly()
    override = get_provider_override(provider)
    override_ok = bool(
        override.get("executable")
        and is_valid_sha256(override.get("executable_sha256"))
        and str(override.get("executable_sha256")).lower() == str(info.get("sha256") or "").lower()
    )
    probe_ok = bool(
        info.get("installed")
        and info.get("pin_ok")
        and override_ok
        and runtime_probe.valid(client_key, info.get("executable"), expected_sha256=info.get("sha256"))
    )
    ok = bool(trust.get("ok") and info.get("pin_ok") and probe_ok)
    checks = {
        "host_trust_ok": bool(trust.get("ok")),
        "host_trust_code": trust.get("code"),
        "host_trust_detail": trust.get("detail"),
        "installed": bool(info.get("installed")),
        "pin_ok": bool(info.get("pin_ok")),
        "override_ok": override_ok,
        "runtime_probe_valid": probe_ok,
    }
    return ok, {"allowed_models": allowed_models, "trust": trust, "info": info, "checks": checks}


def _prerequisite_failure_info(pre: dict[str, Any]) -> tuple[str, str]:
    trust = pre.get("trust") or {}
    checks = pre.get("checks") or {}
    trust_code = str(trust.get("code") or "")
    trust_detail = str(trust.get("detail") or "")
    if trust_code == "DATA_ROOT_PATH_CONFLICT" or "DATA_ROOT_PATH_CONFLICT" in trust_detail:
        return (
            "DATA_ROOT_PATH_CONFLICT",
            f"{trust_detail} (Hint: clear stale env var in PowerShell via `Remove-Item Env:AGENTHUB_DATA_DIR`)",
        )
    failed = [
        name
        for name, ok in (
            ("host_trust", checks.get("host_trust_ok")),
            ("pin_ok", checks.get("pin_ok")),
            ("override_ok", checks.get("override_ok")),
            ("runtime_probe", checks.get("runtime_probe_valid")),
        )
        if not ok
    ]
    detail = f"Run 'provider-setup.cmd quickstart' once first (failed: {', '.join(failed) or 'prerequisites'}"
    if trust_detail and not checks.get("host_trust_ok"):
        detail += f"; host_trust: {trust_detail}"
    detail += ")."
    return "QUICKSTART_REQUIRED", detail


def inspect_project_authorization(
    project: Path | str,
    provider: str,
    client_key: str,
    model: str,
    *,
    extra_models: list[str] | None = None,
    operation_kind: str = "coding",
    inputs: list[str] | None = None,
    expected_artifacts: list[str] | None = None,
) -> dict[str, Any]:
    """Read-only, fail-closed inspection of prerequisites, trust-root tiers, policy, worker, lease, and budget."""
    from . import owner_lease, trust_policy
    from personal import authorization

    proj = Path(project).resolve()
    prereq_ok, pre = _check_run_prerequisites(provider, model, client_key)
    allowed_models = pre["allowed_models"]
    needed_models = [model] + [m for m in (extra_models or []) if m and m != model]
    for extra in needed_models[1:]:
        if extra not in allowed_models:
            raise ValueError(f"MODEL_NOT_IN_CATALOG: {extra}")

    tier_eval: dict[str, Any] | None = None
    for m in needed_models:
        ev = trust_policy.evaluate_tiered_authorization(
            project=proj,
            provider=provider,
            model=m,
            operation_kind=operation_kind,
            inputs=inputs,
            expected_artifacts=expected_artifacts,
        )
        if tier_eval is None or not ev.get("auto_allowed"):
            tier_eval = ev
            if not ev.get("auto_allowed"):
                break
    assert tier_eval is not None

    policy_path = proj / ".agenthub_personal" / "worker_policy.json"
    worker_path = proj / ".agenthub_personal" / "workers" / f"{client_key}.json"
    pol_info = authorization.load_project_policy(proj)
    pol_block = (pol_info.get("block") or {}).get(client_key) or {}
    existing_models = list(pol_block.get("models") or [])
    policy_ok = bool(
        pol_info.get("known")
        and (pol_info.get("block") or {}).get("enabled") is True
        and pol_block.get("enabled") is True
        and all(m in existing_models for m in needed_models)
    )
    worker_doc: dict[str, Any] = {}
    if worker_path.is_file():
        try:
            loaded = json.loads(worker_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                worker_doc = loaded
        except ValueError:
            worker_doc = {}
    worker_ok = bool(
        worker_doc.get("enabled") is True
        and worker_doc.get("real_mode") is True
        and worker_doc.get("real_preflight_approved") is True
        and worker_doc.get("execution_tier") == "LOCAL_TRUSTED_OWNER"
    )
    active_lease = owner_lease.verify_active_lease(cwd=proj, provider=provider)
    lease_ok = active_lease is not None
    b_info = verification.budget(proj, provider)
    rem = b_info.get("remaining")
    budget_ok = isinstance(rem, int) and rem >= 1

    hard_tier2_block = tier_eval.get("reason_code") in (
        "HIGH_RISK_OPERATION_REQUIRES_TTY",
        "TRUST_ROOT_SYMLINK_ESCAPE",
        "PATH_TRAVERSAL_REFUSED",
    )

    if prereq_ok and tier_eval.get("auto_allowed"):
        authorized = True
        blockers: list[str] = []
        reason_code = "OK"
        auth_tier = str(tier_eval.get("tier") or trust_policy.TIER_1)
        auth_source = "trust_root"
        policy_ok = True
        worker_ok = True
        lease_ok = True
        budget_ok = True
    elif prereq_ok and policy_ok and worker_ok and lease_ok and budget_ok and not hard_tier2_block:
        authorized = True
        blockers = []
        reason_code = "OK"
        auth_tier = "EXPLICIT_LEASE"
        auth_source = "owner_lease"
    else:
        authorized = False
        auth_tier = trust_policy.TIER_2
        auth_source = None
        blockers = []
        if not prereq_ok:
            prereq_code, _ = _prerequisite_failure_info(pre)
            blockers.append(prereq_code)
        if hard_tier2_block:
            blockers.append(str(tier_eval["reason_code"]))
        if not policy_ok:
            blockers.append("PROJECT_POLICY_NOT_AUTHORIZED")
        if not worker_ok:
            blockers.append("WORKER_PROFILE_NOT_AUTHORIZED")
        if not lease_ok:
            blockers.append("OWNER_LEASE_REQUIRED")
        if not budget_ok:
            blockers.append("LAUNCH_BUDGET_EXHAUSTED")
        if tier_eval.get("reason_code") in (
            "DAILY_AUTO_LIMIT_EXHAUSTED",
            "MODEL_REQUIRES_TIER2_TTY",
        ) and tier_eval["reason_code"] not in blockers:
            blockers.insert(0, str(tier_eval["reason_code"]))
        reason_code = blockers[0] if blockers else "OK"

    owner_action_command = None
    if not prereq_ok:
        prereq_code, _ = _prerequisite_failure_info(pre)
        if prereq_code == "DATA_ROOT_PATH_CONFLICT":
            owner_action_command = "Remove-Item Env:AGENTHUB_DATA_DIR -ErrorAction SilentlyContinue"
        else:
            owner_action_command = f"provider-setup.cmd quickstart --provider {provider}"
    elif not authorized:
        owner_action_command = (
            f'provider-setup.cmd authorize --project "{proj}" '
            f"--provider {provider} --model {model}"
        )

    return {
        "authorized": authorized,
        "reason_code": reason_code,
        "blockers": blockers,
        "auth_tier": auth_tier,
        "auth_source": auth_source,
        "trust_root": tier_eval.get("trust_root"),
        "daily_budget": tier_eval.get("daily_budget"),
        "tier_evaluation": tier_eval,
        "prerequisites_ok": prereq_ok,
        "policy_ok": policy_ok,
        "worker_ok": worker_ok,
        "lease_ok": lease_ok,
        "budget_ok": budget_ok,
        "lease": active_lease,
        "budget": b_info,
        "owner_action_command": owner_action_command,
        "allowed_models": allowed_models,
        "needed_models": needed_models,
        "existing_models": existing_models,
        "worker_doc": worker_doc,
        "policy_path": policy_path,
        "worker_path": worker_path,
        "prerequisites": pre,
    }


def _ensure_project_authorized_and_leased(
    args,
    project: Path,
    provider: str,
    client_key: str,
    model: str,
    allowed_models: list[str],
    *,
    action_label: str = "run",
    extra_models: list[str] | None = None,
    operation_kind: str = "coding",
    inputs: list[str] | None = None,
    expected_artifacts: list[str] | None = None,
) -> dict[str, Any]:
    from . import owner_lease
    from personal import quota

    grant_launches = int(getattr(args, "grant_launches", 10))
    if not 1 <= grant_launches <= 50:
        raise ValueError("grant_launches must be between 1 and 50")
    hours = int(getattr(args, "hours", 8))
    if not 1 <= hours <= 24:
        raise ValueError("hours must be between 1 and 24")
    timeout = int(getattr(args, "timeout", 180))
    if not 1 <= timeout <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")

    status = inspect_project_authorization(
        project,
        provider,
        client_key,
        model,
        extra_models=extra_models,
        operation_kind=operation_kind,
        inputs=inputs,
        expected_artifacts=expected_artifacts,
    )
    if status["authorized"] and status.get("auth_source") == "trust_root":
        return {
            "budget": status["budget"],
            "lease": status["lease"],
            "auth_tier": status["auth_tier"],
            "auth_source": "trust_root",
            "trust_root": status["trust_root"],
            "daily_budget": status["daily_budget"],
        }

    needed_models = status["needed_models"]
    policy_path = status["policy_path"]
    worker_path = status["worker_path"]
    existing_models = status["existing_models"]
    worker_doc = status["worker_doc"]
    policy_ok = status["policy_ok"]
    worker_ok = status["worker_ok"]
    lease_ok = status["lease_ok"]
    budget_ok = status["budget_ok"]

    if not (policy_ok and worker_ok and lease_ok and budget_ok):
        _require_interactive_console(args, action_label)
        if not getattr(args, "yes", False) and not _is_test_harness(args):
            print(
                f"Authorize '{project}' for {provider} ({', '.join(needed_models)}) with {hours}h session lease and {grant_launches} launches?",
                file=sys.stderr,
            )
            ans = input("Proceed? (y/N): ").strip().lower()
            if ans not in ("y", "yes"):
                raise PermissionError(f"OWNER_ABORTED: {action_label} authorization cancelled by owner")

        if not policy_ok:
            existing_doc: dict[str, Any] = {}
            if policy_path.is_file():
                try:
                    loaded = json.loads(policy_path.read_text(encoding="utf-8-sig"))
                    if isinstance(loaded, dict):
                        existing_doc = loaded
                except ValueError:
                    existing_doc = {}
            projects_map = dict(existing_doc.get("projects") or {})
            proj_block = dict(projects_map.get(project.name) or {})
            proj_block["enabled"] = True
            default_models = list(existing_models)
            for m in needed_models:
                if m in allowed_models and m not in default_models:
                    default_models.append(m)
            if client_key == "antigravity":
                for m in ("gemini-4-hydrogen-medium", "gemini-4-neon-medium", "claude-sonnet-5-5-medium", "gemini-4-hydrogen-high"):
                    if m in allowed_models and m not in default_models:
                        default_models.append(m)
            proj_block[client_key] = {
                "enabled": True,
                "auth_status": "logged_in",
                "subscription_status": "available",
                "models": default_models,
                **({"reasoning_efforts": ["low", "medium", "high"]} if client_key == "codex" else {}),
            }
            projects_map[project.name] = proj_block
            existing_doc["projects"] = projects_map
            atomic_write_json(policy_path, existing_doc)

        if not worker_ok:
            new_worker = dict(worker_doc) if isinstance(worker_doc, dict) else {}
            new_worker.update({
                "schema": "agenthub.worker-profile/1",
                "enabled": True,
                "test_only": False,
                "execution_tier": "LOCAL_TRUSTED_OWNER",
                "real_mode": True,
                "real_preflight_approved": True,
                "model": model,
                "timeout_seconds": timeout,
                "retry_policy": "FORBIDDEN",
            })
            if client_key == "antigravity":
                new_worker.setdefault("mode", "accept-edits")
                new_worker.setdefault("output_format", "stream-json")
                new_worker.setdefault("allow_file_tools", True)
            atomic_write_json(worker_path, new_worker)

        if not lease_ok:
            owner_lease.grant_lease(project, providers=[provider], hours=hours)

        if not budget_ok:
            quota.grant(str(project), provider, "execute", grant_launches)

    active_lease = owner_lease.verify_active_lease(cwd=project, provider=provider)
    return {
        "budget": verification.budget(project, provider),
        "lease": active_lease,
    }


def _execute_single_run(
    *,
    project: Path,
    provider: str,
    client_key: str,
    model: str,
    effort: str | None,
    prompt_text: str,
    input_relpaths: list[str] | None,
    expected_artifacts: list[str],
    timeout: int,
    step_id: str = "run-step-01",
    plan_id: str | None = None,
    delivery_tree: Path | None = None,
    operation_kind: str = "coding",
) -> dict[str, Any]:
    from agenthub_orchestration.dispatch import execute_owner_step

    inputs = _resolve_project_inputs(project, input_relpaths)
    run_token = secrets.token_hex(8)
    request = {
        "project": str(project),
        "task_id": f"v05-run-{client_key}-{run_token}",
        "leader_task_id": f"v05-run-{client_key}-{run_token}",
        "plan_id": plan_id or f"v05-run-{client_key}",
        "step_id": step_id,
        "run_id": f"v05-run-{client_key}-{run_token}",
        "attempt": 1,
        "attempt_id": f"att-{run_token}",
        "agent": client_key,
        "client_id": provider,
        "model": model,
        "reasoning_effort": effort,
        "role": "execute",
        "origin": "cli",
        "entrypoint": "cli",
        "execution_tier": "LOCAL_TRUSTED_OWNER",
        "operation_kind": operation_kind,
        "budget": {"unit": "launches", "max_launches": 1},
        "retry_policy": "FORBIDDEN",
        "prompt": prompt_text,
        "inputs": inputs,
        "expected_artifacts": list(expected_artifacts),
        "timeout_seconds": timeout,
    }
    result = execute_owner_step(request, delivery_tree=delivery_tree)
    if result.get("model_requests") == 0:
        return dict(result, schema="agenthub.provider-run/1")
    stderr_tail = str(result.get("stderr_tail") or "").strip()
    if not stderr_tail:
        err_lines = [
            str(ev.get("text") or "").strip()
            for ev in (result.get("events") or [])
            if isinstance(ev, dict) and ev.get("kind") in ("stderr", "error") and ev.get("text")
        ]
        if err_lines:
            stderr_tail = "\n".join(err_lines)[-2000:]
    detail = str(result.get("detail") or result.get("reason_detail") or result.get("error") or "").strip()
    after = verification.budget(project, provider)
    from agenthub_orchestration.usage import build_usage_accounting, provider_request_count
    accounting = build_usage_accounting(
        receipt=result, test_only=False, adapter_kind=client_key,
        settlement=result.get("quota_settlement"))
    return {
        "schema": "agenthub.provider-run/1",
        "status": result.get("status"),
        "reason_code": result.get("reason_code"),
        "reason_detail": detail,
        "detail": detail,
        "stderr_tail": stderr_tail,
        "attempt_id": request["attempt_id"],
        "run_id": request["run_id"],
        "requested_model": model,
        "reported_model": result.get("reported_model") or "UNKNOWN",
        "model_match": result.get("model_match"),
        "usage": result.get("usage"),
        "artifacts": result.get("artifacts") or [],
        "budget_after": after,
        "quota_settlement": result.get("quota_settlement"),
        "launch_started": result.get("launch_started"),
        "usage_accounting": accounting,
        "model_requests": provider_request_count(accounting),
        "production_eligible": False,
    }


def cmd_authorize(args) -> dict[str, Any]:
    project = Path(args.project).resolve()
    if not project.is_dir():
        raise FileNotFoundError(f"project directory does not exist: {project}")
    provider = args.provider
    client_key = "antigravity" if provider == "antigravity-cli" else "codex"
    model = str(args.model or "").strip()
    ok, pre = _check_run_prerequisites(provider, model, client_key)
    if not ok:
        r_code, r_detail = _prerequisite_failure_info(pre)
        return {
            "schema": "agenthub.provider-authorize/1",
            "ok": False,
            "reason_code": r_code,
            "reason_detail": r_detail,
            "detail": r_detail,
            "checks": pre.get("checks"),
            "model_requests": 0,
        }
    auth_info = _ensure_project_authorized_and_leased(
        args,
        project,
        provider,
        client_key,
        model,
        pre["allowed_models"],
        action_label="authorize",
    )
    lease = auth_info.get("lease") or {}
    return {
        "schema": "agenthub.provider-authorize/1",
        "ok": True,
        "provider": provider,
        "project": str(project),
        "model": model,
        "lease_id": lease.get("lease_id"),
        "lease_expires_at": lease.get("expires_at"),
        "budget": auth_info.get("budget"),
        "model_requests": 0,
    }


def _resolve_cli_inputs(project: Path, args) -> tuple[list[str], dict[str, Any] | None]:
    explicit_inputs = list(getattr(args, "input", None) or [])
    from_git_diff = getattr(args, "from_git_diff", None)
    if from_git_diff is None:
        return explicit_inputs, None

    from . import git_context

    base_ref = None if str(from_git_diff).strip() in ("", "AUTO") else str(from_git_diff).strip()
    max_files = int(getattr(args, "max_diff_files", git_context.DEFAULT_MAX_FILES))
    max_total_bytes = int(getattr(args, "max_diff_bytes", git_context.DEFAULT_MAX_TOTAL_BYTES))
    include_deps = not bool(getattr(args, "no_diff_deps", False))
    dep_summary_mode = str(getattr(args, "dep_summary_mode", git_context.DEFAULT_DEP_SUMMARY_MODE) or git_context.DEFAULT_DEP_SUMMARY_MODE)
    ctx = git_context.collect_git_diff_context(
        project,
        base_ref=base_ref,
        explicit_inputs=explicit_inputs,
        include_deps=include_deps,
        max_files=max_files,
        max_total_bytes=max_total_bytes,
        dep_summary_mode=dep_summary_mode,
    )
    return list(ctx["inputs"]), ctx


def cmd_run(args) -> dict[str, Any]:
    from . import model_routing

    project = Path(args.project).resolve()
    if not project.is_dir():
        raise FileNotFoundError(f"project directory does not exist: {project}")
    timeout = int(args.timeout)
    if not 1 <= timeout <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")

    route = model_routing.resolve_provider_and_model(
        project=project,
        provider=getattr(args, "provider", None),
        model=getattr(args, "model", None),
        role=str(getattr(args, "task_kind", None) or "coding"),
        risk=str(getattr(args, "risk", None) or "low"),
        goal=str(getattr(args, "prompt", None) or ""),
        files_touched=len(getattr(args, "expected_artifact", None) or [1]),
    )
    if route["blocked"]:
        return {
            "schema": "agenthub.provider-run/1",
            "status": "BLOCKED",
            "reason_code": route["reason_code"],
            "reason_detail": route["reason_detail"],
            "detail": route["reason_detail"],
            "model_router": route["model_router"],
            "model_requests": 0,
        }

    provider = route["provider"]
    client_key = route["client_key"]
    model = route["model"]
    ok, pre = _check_run_prerequisites(provider, model, client_key)
    if not ok:
        r_code, r_detail = _prerequisite_failure_info(pre)
        return {
            "schema": "agenthub.provider-run/1",
            "status": "BLOCKED",
            "reason_code": r_code,
            "reason_detail": r_detail,
            "detail": r_detail,
            "checks": pre.get("checks"),
            "requested_model": model,
            "model_router": route["model_router"],
            "model_requests": 0,
        }

    input_relpaths, git_ctx = _resolve_cli_inputs(project, args)
    if git_ctx is not None and not input_relpaths:
        return {
            "schema": "agenthub.provider-run/1",
            "status": "BLOCKED",
            "reason_code": "GIT_DIFF_EMPTY",
            "reason_detail": "No changed files or explicit inputs found for --from-git-diff.",
            "requested_model": model,
            "git_context": git_ctx,
            "model_router": route["model_router"],
            "model_requests": 0,
        }

    _ensure_project_authorized_and_leased(
        args,
        project,
        provider,
        client_key,
        model,
        pre["allowed_models"],
        action_label="run",
        inputs=input_relpaths,
        expected_artifacts=list(args.expected_artifact),
    )
    prompt_text = _resolve_prompt_text(args)
    res = _execute_single_run(
        project=project,
        provider=provider,
        client_key=client_key,
        model=model,
        effort=getattr(args, "effort", None),
        prompt_text=prompt_text,
        input_relpaths=input_relpaths,
        expected_artifacts=list(args.expected_artifact),
        timeout=timeout,
    )
    res["model_router"] = route["model_router"]
    if git_ctx is not None:
        res["git_context"] = git_ctx
    return res


def _run_local_verify_cmd(project: Path, cmd_text: str, timeout: int) -> dict[str, Any]:
    proc = subprocess.run(
        cmd_text,
        cwd=str(project),
        shell=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "command": cmd_text,
        "output_tail": combined[-3000:],
        "model_requests": 0,
    }


def _dedup_relpaths(*groups: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for raw in group or []:
            rel = str(raw or "").strip().replace("\\", "/")
            if rel and rel not in seen:
                seen.add(rel)
                out.append(rel)
    return out


def cmd_workflow_run(
    args,
    *,
    progress_callback: Callable[[str, str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    from . import model_routing

    def _emit(stage: str, status: str, payload: dict[str, Any] | None = None) -> None:
        if progress_callback is None:
            return
        try:
            progress_callback(stage, status, payload or {})
        except Exception:
            pass

    project = Path(args.project).resolve()
    if not project.is_dir():
        raise FileNotFoundError(f"project directory does not exist: {project}")
    timeout = int(args.timeout)
    verify_timeout = int(getattr(args, "verify_timeout", 120))
    escalation_threshold = int(getattr(args, "escalation_threshold", 2))
    max_rework_rounds = int(getattr(args, "max_rework_rounds", 3))
    if not 1 <= timeout <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")
    if not 1 <= verify_timeout <= 600:
        raise ValueError("verify_timeout must be between 1 and 600 seconds")
    if not 1 <= escalation_threshold <= 5:
        raise ValueError("escalation_threshold must be between 1 and 5")
    if not 1 <= max_rework_rounds <= 10:
        raise ValueError("max_rework_rounds must be between 1 and 10")

    raw_provider = getattr(args, "provider", "antigravity-cli")
    raw_impl_model = getattr(args, "implement_model", "gemini-4-hydrogen-medium")
    raw_rev_model = getattr(args, "review_model", "claude-sonnet-5-5-medium")
    review_artifact = str(getattr(args, "review_artifact", "outputs/review_report.md") or "").strip()
    verify_cmd = str(getattr(args, "verify_cmd", None) or "").strip()
    auto_repair = bool(getattr(args, "auto_repair", False))
    review_only = bool(getattr(args, "review_only", False))
    expected = list(getattr(args, "expected_artifact", None) or [])
    task_kind = str(getattr(args, "task_kind", None) or "coding")
    risk = str(getattr(args, "risk", None) or "low")

    if not review_only and not expected:
        raise ValueError("INPUT_INVALID: --expected-artifact is required unless --review-only is set")
    if review_only and not review_artifact:
        raise ValueError("INPUT_INVALID: --review-only requires a non-empty --review-artifact")
    if review_only and auto_repair and not expected:
        raise ValueError("INPUT_INVALID: --auto-repair requires --expected-artifact")

    router_summary: dict[str, Any] = {}
    impl_route: dict[str, Any] | None = None
    if not review_only:
        impl_route = model_routing.resolve_provider_and_model(
            project=project,
            provider=raw_provider,
            model=raw_impl_model,
            role=task_kind,
            risk=risk,
            goal=str(getattr(args, "prompt", None) or ""),
            files_touched=len(expected),
        )
        router_summary["implement"] = impl_route["model_router"]
        if impl_route["blocked"]:
            return {
                "schema": "agenthub.provider-workflow-run/1",
                "status": "BLOCKED",
                "reason_code": impl_route["reason_code"],
                "reason_detail": impl_route["reason_detail"],
                "detail": impl_route["reason_detail"],
                "stages": {},
                "model_router": router_summary,
                "model_requests": 0,
            }

    rev_route: dict[str, Any] | None = None
    if review_artifact:
        rev_provider_in = impl_route["provider"] if impl_route is not None else raw_provider
        rev_route = model_routing.resolve_provider_and_model(
            project=project,
            provider=rev_provider_in,
            model=raw_rev_model,
            role="review",
            risk=risk,
            goal=str(getattr(args, "review_focus", None) or getattr(args, "prompt", None) or ""),
            files_touched=len(expected) or 1,
            needs_review=True,
        )
        router_summary["review"] = rev_route["model_router"]
        if rev_route["blocked"]:
            return {
                "schema": "agenthub.provider-workflow-run/1",
                "status": "BLOCKED",
                "reason_code": rev_route["reason_code"],
                "reason_detail": rev_route["reason_detail"],
                "detail": rev_route["reason_detail"],
                "stages": {},
                "model_router": router_summary,
                "model_requests": 0,
            }

    active_route = rev_route if review_only else impl_route
    assert active_route is not None
    provider = active_route["provider"]
    client_key = active_route["client_key"]
    implement_model = impl_route["model"] if impl_route is not None else str(raw_impl_model or "").strip()
    review_model = rev_route["model"] if rev_route is not None else str(raw_rev_model or "").strip()

    primary_model = review_model if review_only else implement_model
    ok, pre = _check_run_prerequisites(provider, primary_model, client_key)
    if not review_only and review_artifact and review_model not in pre["allowed_models"]:
        raise ValueError(f"MODEL_NOT_IN_CATALOG: {review_model}")
    if not ok:
        r_code, r_detail = _prerequisite_failure_info(pre)
        return {
            "schema": "agenthub.provider-workflow-run/1",
            "status": "BLOCKED",
            "reason_code": r_code,
            "reason_detail": r_detail,
            "detail": r_detail,
            "checks": pre.get("checks"),
            "stages": {},
            "model_router": router_summary,
            "model_requests": 0,
        }

    base_inputs, git_ctx = _resolve_cli_inputs(project, args)
    if git_ctx is not None and not base_inputs:
        return {
            "schema": "agenthub.provider-workflow-run/1",
            "status": "BLOCKED",
            "reason_code": "GIT_DIFF_EMPTY",
            "reason_detail": "No changed files or explicit inputs found for --from-git-diff.",
            "detail": "No changed files or explicit inputs found for --from-git-diff.",
            "stages": {},
            "git_context": git_ctx,
            "model_router": router_summary,
            "model_requests": 0,
        }

    review_extra_inputs = list(getattr(args, "review_input", None) or [])
    rev_inputs = _dedup_relpaths(base_inputs, expected, review_extra_inputs)
    if review_only and not rev_inputs:
        return {
            "schema": "agenthub.provider-workflow-run/1",
            "status": "BLOCKED",
            "reason_code": "INPUT_REQUIRED",
            "reason_detail": "--review-only requires at least one --input, --review-input, or --from-git-diff file.",
            "detail": "--review-only requires at least one --input, --review-input, or --from-git-diff file.",
            "stages": {},
            "model_router": router_summary,
            "model_requests": 0,
        }

    _ensure_project_authorized_and_leased(
        args,
        project,
        provider,
        client_key,
        primary_model,
        pre["allowed_models"],
        action_label="workflow-run",
        extra_models=(None if review_only else ([review_model] if review_artifact else None)),
        operation_kind="readonly_review" if review_only else "coding",
        inputs=rev_inputs if review_only else base_inputs,
        expected_artifacts=[review_artifact] if review_only else expected,
    )

    stages: dict[str, Any] = {}
    # A missing provider observation is UNKNOWN, never an implicit 1.
    model_requests: int | None = 0

    def _record_stage(name, receipt):
        nonlocal model_requests
        stages[name] = receipt
        count = receipt.get("model_requests")
        if model_requests is None or type(count) is not int:
            model_requests = None
        else:
            model_requests += count
        status = receipt.get("status")
        uncertain = status not in {"RESULT_READY", "BLOCKED", "FAILED", "REJECTED", "TIMEOUT", "CANCELLED"}
        _emit(name, "UNCERTAIN" if uncertain else ("DONE" if status == "RESULT_READY" else "FAILED"),
              {"result": receipt, "model_requests": model_requests})
        if uncertain:
            return {
                "schema": "agenthub.provider-workflow-run/1", "status": "UNCERTAIN",
                "failed_stage": name, "stages": stages, "model_requests": model_requests,
                "reason_code": receipt.get("reason_code") or "UNKNOWN_REQUIRES_RECONCILE",
                "reconcile_required": True, "replay_allowed": False, "production_eligible": False,
            }
        return None

    if not review_only:
        _emit("implement", "RUNNING", {"model": implement_model})
        prompt_text = _resolve_prompt_text(args)
        impl_res = _execute_single_run(
            project=project,
            provider=provider,
            client_key=client_key,
            model=implement_model,
            effort=getattr(args, "effort", None),
            prompt_text=prompt_text,
            input_relpaths=base_inputs,
            expected_artifacts=expected,
            timeout=timeout,
            step_id="implement",
            plan_id="antigravity_dual_model",
            operation_kind="coding",
        )
        if stopped := _record_stage("implement", impl_res):
            return stopped
        if impl_res.get("status") != "RESULT_READY":
            out = {
                "schema": "agenthub.provider-workflow-run/1",
                "status": "FAILED",
                "failed_stage": "implement",
                "reason_code": impl_res.get("reason_code"),
                "reason_detail": impl_res.get("reason_detail"),
                "detail": impl_res.get("detail") or impl_res.get("reason_detail"),
                "stderr_tail": impl_res.get("stderr_tail") or "",
                "stages": stages,
                "model_requests": model_requests,
                "budget_after": impl_res.get("budget_after"),
                "production_eligible": False,
            }
            if git_ctx is not None:
                out["git_context"] = git_ctx
            return out

    verify_ok = True
    consecutive_verify_failures = 0
    if verify_cmd:
        _emit("verify", "RUNNING", {"command": verify_cmd})
        v1 = _run_local_verify_cmd(project, verify_cmd, verify_timeout)
        stages["verify"] = v1
        verify_ok = bool(v1["ok"])
        if not verify_ok:
            consecutive_verify_failures += 1
        _emit("verify", "DONE" if verify_ok else "FAILED", {"result": v1})

    review_ok = True
    if review_artifact:
        _emit("independent_review", "RUNNING", {"model": review_model, "review_artifact": review_artifact})
        rev_prompt = _resolve_review_prompt_text(
            args,
            target_files=expected or rev_inputs,
            review_artifact=review_artifact,
        )
        rev_res = _execute_single_run(
            project=project,
            provider=provider,
            client_key=client_key,
            model=review_model,
            effort=None,
            prompt_text=rev_prompt,
            input_relpaths=rev_inputs,
            expected_artifacts=[review_artifact],
            timeout=timeout,
            step_id="independent_review",
            plan_id="antigravity_dual_model",
            operation_kind="readonly_review",
        )
        if stopped := _record_stage("independent_review", rev_res):
            return stopped
        review_ok = rev_res.get("status") == "RESULT_READY"

    escalation_info: dict[str, Any] = {
        "triggered": False,
        "threshold": escalation_threshold,
        "consecutive_failures": consecutive_verify_failures,
    }
    rework_rounds = 0
    rework_failures: list[dict[str, Any]] = []

    def _rework_breaker_response() -> dict[str, Any]:
        detail = (
            f"Rework circuit breaker tripped after {rework_rounds} failed rounds "
            f"(max_rework_rounds={max_rework_rounds}); hand back for human review."
        )
        out = {
            "schema": "agenthub.provider-workflow-run/1",
            "status": "FAILED",
            "failed_stage": "rework_circuit_breaker",
            "reason_code": "REWORK_CIRCUIT_BREAKER",
            "reason_detail": detail,
            "detail": detail,
            "rework_rounds": rework_rounds,
            "max_rework_rounds": max_rework_rounds,
            "rework_failures": rework_failures,
            "stages": stages,
            "model_router": router_summary,
            "escalation": escalation_info,
            "model_requests": model_requests,
            "production_eligible": False,
        }
        if git_ctx is not None:
            out["git_context"] = git_ctx
        return out

    if auto_repair and (not verify_ok or (review_artifact and review_ok)):
        repair_inputs = _dedup_relpaths(base_inputs, expected, [review_artifact] if review_artifact and review_ok else [])
        if verify_cmd and not verify_ok:
            base_attempts = min(max_rework_rounds, max(1, escalation_threshold - consecutive_verify_failures))
            last_verify = stages.get("verify") or {}
            for attempt_idx in range(base_attempts):
                if rework_rounds >= max_rework_rounds:
                    return _rework_breaker_response()
                step_name = "repair" if attempt_idx == 0 else f"repair_{attempt_idx + 1}"
                _emit(step_name, "RUNNING", {"model": implement_model})
                err_hint = ""
                if last_verify.get("output_tail"):
                    err_hint = " Local test error tail: " + str(last_verify["output_tail"])[-600:].replace("\n", " ")
                repair_prompt = (
                    f"Apply valid high/medium fixes from {review_artifact or 'verification'} cleanly into "
                    f"{', '.join(expected)} without breaking passing behavior.{err_hint}"
                )
                rep_res = _execute_single_run(
                    project=project,
                    provider=provider,
                    client_key=client_key,
                    model=implement_model,
                    effort=getattr(args, "effort", None),
                    prompt_text=repair_prompt,
                    input_relpaths=repair_inputs,
                    expected_artifacts=expected,
                    timeout=timeout,
                    step_id=step_name,
                    plan_id="antigravity_dual_model",
                    operation_kind="coding",
                )
                if stopped := _record_stage(step_name, rep_res):
                    return stopped
                if rep_res.get("status") != "RESULT_READY":
                    out = {
                        "schema": "agenthub.provider-workflow-run/1",
                        "status": "FAILED",
                        "failed_stage": step_name,
                        "reason_code": rep_res.get("reason_code"),
                        "reason_detail": rep_res.get("reason_detail"),
                        "detail": rep_res.get("detail") or rep_res.get("reason_detail"),
                        "stderr_tail": rep_res.get("stderr_tail") or "",
                        "stages": stages,
                        "model_router": router_summary,
                        "escalation": escalation_info,
                        "model_requests": model_requests,
                        "budget_after": rep_res.get("budget_after"),
                        "production_eligible": False,
                    }
                    if git_ctx is not None:
                        out["git_context"] = git_ctx
                    return out

                _emit("final_verify", "RUNNING", {"command": verify_cmd})
                v_cur = _run_local_verify_cmd(project, verify_cmd, verify_timeout)
                stages["final_verify"] = v_cur
                last_verify = v_cur
                verify_ok = bool(v_cur["ok"])
                _emit("final_verify", "DONE" if verify_ok else "FAILED", {"result": v_cur})
                if verify_ok:
                    break
                consecutive_verify_failures += 1
                rework_rounds += 1
                rework_failures.append({
                    "round": rework_rounds,
                    "stage": step_name,
                    "exit_code": v_cur.get("exit_code"),
                    "summary": str(v_cur.get("output_tail") or "")[-300:],
                })

            escalation_info["consecutive_failures"] = consecutive_verify_failures
            if not verify_ok and rework_rounds >= max_rework_rounds:
                return _rework_breaker_response()
            if not verify_ok and consecutive_verify_failures >= escalation_threshold:
                esc_model = model_routing.next_escalation_model(
                    provider,
                    implement_model,
                    allowed_models=pre["allowed_models"],
                )
                if esc_model:
                    esc_auth = inspect_project_authorization(
                        project,
                        provider,
                        client_key,
                        esc_model,
                        operation_kind="coding",
                        inputs=repair_inputs,
                        expected_artifacts=expected,
                    )
                    if not esc_auth["authorized"]:
                        escalation_info = {
                            "triggered": True,
                            "executed": False,
                            "status": "BLOCKED",
                            "from_model": implement_model,
                            "to_model": esc_model,
                            "threshold": escalation_threshold,
                            "consecutive_failures": consecutive_verify_failures,
                            "reason_code": esc_auth["reason_code"],
                            "auth_tier": esc_auth.get("auth_tier"),
                        }
                        stages["escalation"] = escalation_info
                    else:
                        _emit("repair_escalated", "RUNNING", {"from_model": implement_model, "to_model": esc_model})
                        err_hint = ""
                        if last_verify.get("output_tail"):
                            err_hint = " Local test error tail: " + str(last_verify["output_tail"])[-600:].replace("\n", " ")
                        esc_prompt = (
                            f"Previous attempts with {implement_model} failed verification {consecutive_verify_failures} times. "
                            f"Apply a decisive fix into {', '.join(expected)} without breaking passing behavior.{err_hint}"
                        )
                        esc_res = _execute_single_run(
                            project=project,
                            provider=provider,
                            client_key=client_key,
                            model=esc_model,
                            effort=getattr(args, "effort", None),
                            prompt_text=esc_prompt,
                            input_relpaths=repair_inputs,
                            expected_artifacts=expected,
                            timeout=timeout,
                            step_id="repair_escalated",
                            plan_id="antigravity_dual_model",
                            operation_kind="coding",
                        )
                        if stopped := _record_stage("repair_escalated", esc_res):
                            return stopped
                        escalation_info = {
                            "triggered": True,
                            "executed": True,
                            "status": esc_res.get("status"),
                            "from_model": implement_model,
                            "to_model": esc_model,
                            "threshold": escalation_threshold,
                            "consecutive_failures": consecutive_verify_failures,
                            "auth_tier": esc_auth.get("auth_tier"),
                        }
                        if esc_res.get("status") == "RESULT_READY":
                            _emit("final_verify", "RUNNING", {"command": verify_cmd})
                            v_esc = _run_local_verify_cmd(project, verify_cmd, verify_timeout)
                            stages["final_verify"] = v_esc
                            verify_ok = bool(v_esc["ok"])
                            _emit("final_verify", "DONE" if verify_ok else "FAILED", {"result": v_esc})
                            if not verify_ok:
                                rework_rounds += 1
                                rework_failures.append({
                                    "round": rework_rounds,
                                    "stage": "repair_escalated",
                                    "exit_code": v_esc.get("exit_code"),
                                    "summary": str(v_esc.get("output_tail") or "")[-300:],
                                })
                                if rework_rounds >= max_rework_rounds:
                                    return _rework_breaker_response()
        else:
            _emit("repair", "RUNNING", {"model": implement_model})
            repair_prompt = (
                f"Apply valid high/medium fixes from {review_artifact or 'verification'} cleanly into "
                f"{', '.join(expected)} without breaking passing behavior."
            )
            rep_res = _execute_single_run(
                project=project,
                provider=provider,
                client_key=client_key,
                model=implement_model,
                effort=getattr(args, "effort", None),
                prompt_text=repair_prompt,
                input_relpaths=repair_inputs,
                expected_artifacts=expected,
                timeout=timeout,
                step_id="repair",
                plan_id="antigravity_dual_model",
                operation_kind="coding",
            )
            if stopped := _record_stage("repair", rep_res):
                return stopped
            if rep_res.get("status") != "RESULT_READY":
                out = {
                    "schema": "agenthub.provider-workflow-run/1",
                    "status": "FAILED",
                    "failed_stage": "repair",
                    "reason_code": rep_res.get("reason_code"),
                    "reason_detail": rep_res.get("reason_detail"),
                    "detail": rep_res.get("detail") or rep_res.get("reason_detail"),
                    "stderr_tail": rep_res.get("stderr_tail") or "",
                    "stages": stages,
                    "model_router": router_summary,
                    "escalation": escalation_info,
                    "model_requests": model_requests,
                    "budget_after": rep_res.get("budget_after"),
                    "production_eligible": False,
                }
                if git_ctx is not None:
                    out["git_context"] = git_ctx
                return out
            if verify_cmd:
                _emit("final_verify", "RUNNING", {"command": verify_cmd})
                v2 = _run_local_verify_cmd(project, verify_cmd, verify_timeout)
                stages["final_verify"] = v2
                verify_ok = bool(v2["ok"])
                _emit("final_verify", "DONE" if verify_ok else "FAILED", {"result": v2})

    final_ok = bool(verify_ok and review_ok)
    out: dict[str, Any] = {
        "schema": "agenthub.provider-workflow-run/1",
        "status": "SUCCEEDED" if final_ok else "FAILED",
        "stages": stages,
        "model_router": router_summary,
        "escalation": escalation_info,
        "model_requests": model_requests,
        "budget_after": verification.budget(project, provider),
        "production_eligible": False,
    }
    if not final_ok:
        if not review_ok and "independent_review" in stages:
            rev_s = stages["independent_review"]
            out["failed_stage"] = "independent_review"
            out["reason_code"] = rev_s.get("reason_code")
            out["reason_detail"] = rev_s.get("reason_detail")
            out["detail"] = rev_s.get("detail") or rev_s.get("reason_detail")
            out["stderr_tail"] = rev_s.get("stderr_tail") or ""
        elif not verify_ok:
            v_stage = stages.get("final_verify") or stages.get("verify") or {}
            out["failed_stage"] = "final_verify" if "final_verify" in stages else "verify"
            out["reason_code"] = "VERIFY_CMD_FAILED"
            out["reason_detail"] = v_stage.get("output_tail") or "local verify command failed"
            out["detail"] = out["reason_detail"]
    if git_ctx is not None:
        out["git_context"] = git_ctx
    return out


def cmd_budget(args) -> dict[str, Any]:
    from personal import quota

    proj = Path(args.project).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f"project directory does not exist: {proj}")
    if args.budget_cmd == "status":
        snap = quota.snapshot(proj)
        return {
            "schema": "agenthub.provider-budget-status/1",
            "ok": True,
            "project": str(proj),
            "snapshot": snap,
            "model_requests": 0,
        }
    if args.budget_cmd == "reconcile":
        client_key = None
        if getattr(args, "provider", None):
            client_key = "antigravity-cli" if args.provider == "antigravity-cli" else "codex"
        res = quota.reconcile_uncertain(
            proj,
            client=client_key,
            outcome=str(getattr(args, "outcome", "released") or "released"),
            evidence=str(getattr(args, "evidence", "cli budget reconcile") or "cli budget reconcile"),
            stale_after_seconds=float(getattr(args, "stale_after_seconds", 0) or 0),
        )
        return {
            "schema": "agenthub.provider-budget-reconcile/1",
            "ok": bool(res.get("ok")),
            "project": str(proj),
            **res,
            "model_requests": 0,
        }
    raise ValueError(f"unknown budget subcommand: {args.budget_cmd}")


def cmd_verify_plan(args) -> dict[str, Any]:
    work = Path(args.work).resolve()
    if work.exists() and (not work.is_dir() or any(work.iterdir())):
        raise ValueError("VERIFICATION_WORK_NOT_EMPTY: use a new directory for each plan")
    (work / "src").mkdir(parents=True, exist_ok=False)
    (work / "tests").mkdir(parents=True, exist_ok=True)
    personal_dir = work / ".agenthub_personal"
    personal_dir.mkdir(parents=True, exist_ok=True)

    (work / "src" / "sample_math.py").write_text(
        verification.SAMPLE,
        encoding="utf-8",
        newline="\n",
    )
    (work / "tests" / "test_sample_math.py").write_text(
        "import unittest\nfrom src.sample_math import add\n\n"
        "class SampleTest(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
        "if __name__ == '__main__':\n    unittest.main()\n",
        encoding="utf-8",
        newline="\n",
    )
    provider_key = "antigravity" if args.provider == "antigravity-cli" else "codex"
    worker_dir = personal_dir / "workers"
    worker_dir.mkdir(parents=True, exist_ok=True)
    profile_path = worker_dir / f"{provider_key}.json"
    profile_created = not profile_path.exists()
    if profile_created:
        worker_profile: dict[str, Any] = {
            "schema": "agenthub.worker-profile/1",
            "enabled": False,
            "test_only": False,
            "execution_tier": "LOCAL_TRUSTED_OWNER",
            "real_mode": False,
            "real_preflight_approved": False,
            "model": args.model,
            "timeout_seconds": 120,
            "retry_policy": "FORBIDDEN",
        }
        if provider_key == "antigravity":
            worker_profile.update({
                "mode": "accept-edits",
                "output_format": "stream-json",
                "allow_file_tools": True,
            })
        atomic_write_json(profile_path, worker_profile)

    runbook = [
        f"1. Inspect readiness without a model call: provider-setup.cmd doctor --project \"{work}\" --json",
        f"2. Pin only this local executable and SHA-256: provider-setup.cmd pin-sync --provider {args.provider}",
        f"2a. Inspect all blockers with provider-setup.cmd verify-check --provider {args.provider} "
        f'--model {args.model} --work "{work}" --json. No model is launched.',
        f"2b. After owner review, record the separate runtime version probe for {provider_key}. "
        "Configure the exact local worker_policy.json project entry, authentication and subscription. "
        "Do not infer authorization or quota from discovery.",
        "3. Review LOCAL_TRUSTED_OWNER: DPAPI-protected local keys, owner TTY, one-launch budget, "
        "authorized project, and Job Object lifecycle; this is NOT a security sandbox or production isolation.",
        "4. If Host Trust is not provisioned, the owner provisions LOCAL_TRUSTED_OWNER from a local TTY "
        "and acknowledges the displayed NOT_A_SANDBOX claim.",
        f"5. Separately approve exactly one execute launch for {args.provider} on this project. "
        "The approval is an external project budget grant; verify-run does not create or increase it. "
        "Only after approval, set budget_approval to OWNER_APPROVED_SEPARATELY in verify_plan.json.",
        f"6. After approval only, review and explicitly enable \"{profile_path}\" with "
        "enabled=true, real_mode=true, and real_preflight_approved=true; keep execution_tier=LOCAL_TRUSTED_OWNER.",
        "7. From a local TTY, run verify-run once. Personally type the displayed attempt challenge. "
        "Any failure after launch begins is terminal; retry is forbidden.",
    ]
    plan = {
        "schema": "agenthub.provider-verify-plan/1",
        "provider": args.provider,
        "execution_tier": "LOCAL_TRUSTED_OWNER",
        "model": args.model,
        "work_dir": str(work),
        "worker_profile_path": str(profile_path),
        "worker_profile_created_disabled": profile_created,
        "input_sha256": verification.SOURCE_HASH,
        "expected_output": verification.OUTPUT,
        "max_launches": 1,
        "retry": "FORBIDDEN",
        "budget_approval": "PENDING_SEPARATE_OWNER_APPROVAL",
        "tty_confirmation": "REQUIRED_FOR_EACH_PROVIDER_ATTEMPT",
        "production_isolation": "NOT_CLAIMED",
        "live_call_made": False,
        "runbook": runbook,
    }
    atomic_write_json(work / "verify_plan.json", plan)
    return plan


def cmd_verify_run(args) -> dict[str, Any]:
    if getattr(args, "test_harness", False) or os.environ.get("AGENTHUB_DATA_ROOT_MODE") == "test":
        raise PermissionError("REAL_VERIFICATION_FORBIDDEN_IN_TEST_MODE")
    _require_interactive_console(args, "verify-run")
    if not 1 <= args.timeout <= 120:
        raise ValueError("timeout must be between 1 and 120 seconds")
    if not args.confirm_live_budget:
        raise PermissionError("CONFIRM_LIVE_BUDGET_REQUIRED: pass --confirm-live-budget to authorize 1 launch")
    work = Path(args.work).resolve()
    if not work.is_dir():
        raise FileNotFoundError(f"verification workspace does not exist: {work}")

    plan_path = work / "verify_plan.json"
    if not plan_path.is_file():
        return {"schema": "agenthub.provider-verify-report/1", "status": "BLOCKED",
                "reason_code": "VERIFICATION_PLAN_REQUIRED",
                "detail": "create and review verify_plan.json before a bounded run"}
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    error = verification.binding_error(work, plan, args.provider, args.model)
    if error:
        return {"schema": "agenthub.provider-verify-report/1", "status": "BLOCKED",
                "reason_code": error}
    if plan.get("budget_approval") != "OWNER_APPROVED_SEPARATELY":
        return {"schema": "agenthub.provider-verify-report/1", "status": "BLOCKED",
                "reason_code": "USER_BUDGET_REQUIRED",
                "detail": "the owner must separately approve one launch and the project budget before verify-run"}

    profile_path = Path(str(plan.get("worker_profile_path") or ""))
    if not profile_path.is_absolute():
        profile_path = work / profile_path
    if not profile_path.is_file():
        return {"schema": "agenthub.provider-verify-report/1", "status": "BLOCKED",
                "reason_code": "WORKER_PROFILE_REQUIRED",
                "detail": "the owner-reviewed LOCAL_TRUSTED_OWNER provider profile is missing"}
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    if (profile.get("enabled") is not True or profile.get("test_only") is not False
            or profile.get("execution_tier") != "LOCAL_TRUSTED_OWNER"
            or profile.get("real_mode") is not True
            or profile.get("real_preflight_approved") is not True
            or profile.get("model") != args.model
            or profile.get("retry_policy") != "FORBIDDEN"):
        return {"schema": "agenthub.provider-verify-report/1", "status": "BLOCKED",
                "reason_code": "LOCAL_OWNER_PREFLIGHT_NOT_APPROVED",
                "detail": "the owner must explicitly approve this exact provider profile, model, tier, and no-retry policy"}

    trust = verify_host_trust(provider=args.provider)
    if (not trust.get("ok") or trust.get("trust_profile") != "LOCAL_TRUSTED_OWNER"
            or trust.get("execution_mode") != "LOCAL_TRUSTED_OWNER"
            or str(trust.get("isolation_claim") or "").endswith("_NOT_A_SANDBOX") is False):
        return {
            "schema": "agenthub.provider-verify-report/1",
            "status": "BLOCKED",
            "reason_code": trust.get("code") or "LOCAL_OWNER_TRUST_NOT_READY",
            "detail": trust.get("detail") or "LOCAL_TRUSTED_OWNER Host Trust is not verified",
        }

    check = verification.inspect(work, args.provider, args.model, args.effort)
    if check["blockers"]:
        return {"schema": "agenthub.provider-verify-report/1", "status": "BLOCKED",
                "reason_code": check["blockers"][0], "preflight": check}
    from l01 import bridge
    run_token = secrets.token_hex(8)
    provider_key = "antigravity" if args.provider == "antigravity-cli" else "codex"
    request = {
        "project": str(work),
        "task_id": f"v05-verify-{provider_key}-{run_token}",
        "leader_task_id": f"v05-verify-{provider_key}-{run_token}",
        "plan_id": f"v05-verify-{provider_key}",
        "step_id": "verify-step-01",
        "run_id": f"v05-verify-{provider_key}-{run_token}",
        "attempt": 1,
        "attempt_id": f"att-{run_token}",
        "agent": provider_key,
        "client_id": provider_key,
        "model": args.model,
        "reasoning_effort": args.effort,
        "role": "execute",
        "origin": "cli",
        "entrypoint": "cli",
        "execution_tier": "LOCAL_TRUSTED_OWNER",
        "budget": {"unit": "launches", "max_launches": 1},
        "retry_policy": "FORBIDDEN",
        "prompt": verification.PROMPT,
        "inputs": [{"path": verification.SOURCE, "sha256": verification.SOURCE_HASH}],
        "expected_artifacts": [verification.OUTPUT],
        "timeout_seconds": args.timeout,
    }
    try:
        verification.claim(work, request)
    except FileExistsError:
        return {"schema": "agenthub.provider-verify-report/1", "status": "BLOCKED",
                "reason_code": "VERIFICATION_ATTEMPT_EXISTS"}
    try:
        result = bridge.execute_step(request)
        failure = verification.verify_result(work, request, result)
    except Exception as exc:
        # Never repeat a dispatch whose outcome could not be established.
        result = {"status": "UNCERTAIN", "detail": type(exc).__name__}
        failure = "VERIFICATION_OUTCOME_UNKNOWN"
    before = check["budget"]
    after = verification.budget(work, args.provider)
    if not failure and not verification.one_charge(before, after):
        failure = "QUOTA_DELTA_UNVERIFIED"
    report = {
        "schema": "agenthub.provider-verify-report/1",
        "verified_at": utc_now(),
        "provider": args.provider,
        "attempt_id": request["attempt_id"],
        "task_id": request["task_id"],
        "run_id": request["run_id"],
        "requested_model": args.model,
        "reported_model": result.get("reported_model") or "UNKNOWN",
        "model_match": result.get("model_match"),
        "worker_status": result.get("status"),
        "status": ("RESULT_READY" if not failure else
                   "REJECTED" if result.get("status") == "RESULT_READY" else result.get("status")),
        "reason_code": failure or "OK",
        "reason_detail": result.get("detail") or result.get("reason_detail") or result.get("error"),
        "usage": result.get("usage"),
        "artifacts": result.get("artifacts") or [],
        "launch_started": result.get("launch_started"),
        "quota_reservation_id": result.get("quota_reservation_id"),
        "quota_settlement": result.get("quota_settlement"),
        "budget_before": check["budget"],
        "budget_after": after,
        "retry_count": 0,
        "stdout_sha256": result.get("stdout_sha256"),
        "stderr_sha256": result.get("stderr_sha256"),
        "tree_empty": result.get("tree_empty"),
        "trust_profile": trust.get("trust_profile"),
        "isolation_claim": trust.get("isolation_claim"),
        "host_key_id": trust.get("host_key_id"),
        "artifact_verified": failure is None,
        "production_eligible": False,
    }
    atomic_write_json(work / verification.REPORT, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub v0.5 Real Provider Setup & Verification CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Read-only readiness check")
    p_doc.add_argument("--project", help="Optional project directory to inspect")
    p_doc.add_argument("--json", action="store_true")

    p_trust = sub.add_parser("trust", help="Manage Host Trust")
    trust_sub = p_trust.add_subparsers(dest="trust_cmd", required=True)
    p_init = trust_sub.add_parser("init", help="Provision Host Trust and DPAPI keys")
    p_init.add_argument("--profile", default="local-owner", choices=["local-owner", "production-multi-principal"])
    p_init.add_argument("--backend", choices=sorted(BACKEND_ACKS.keys()))
    p_init.add_argument("--allow-provider", action="append")
    p_init.add_argument("--yes-ack", default="")
    p_init.add_argument("--test-harness", action="store_true")
    p_init.add_argument("--json", action="store_true")

    p_pin = sub.add_parser("pin-sync", help="Pin discovered local provider executables in data_root")
    p_pin.add_argument("--provider", default="all", choices=["antigravity-cli", "codex", "all"])
    p_pin.add_argument("--test-harness", action="store_true")
    p_pin.add_argument("--json", action="store_true")

    p_plan = sub.add_parser("verify-plan", help="Create isolated 1-launch verification plan")
    p_plan.add_argument("--provider", required=True, choices=["antigravity-cli", "codex"])
    p_plan.add_argument("--model", required=True)
    p_plan.add_argument("--work", required=True)
    p_plan.add_argument("--json", action="store_true")

    p_check = sub.add_parser("verify-check", help="Inspect one plan without granting or running")
    p_check.add_argument("--provider", required=True, choices=["antigravity-cli", "codex"])
    p_check.add_argument("--model", required=True)
    p_check.add_argument("--work", required=True)
    p_check.add_argument("--effort", default=None)
    p_check.add_argument("--json", action="store_true")

    p_run = sub.add_parser("verify-run", help="Execute 1 bounded verification launch")
    p_run.add_argument("--provider", required=True, choices=["antigravity-cli", "codex"])
    p_run.add_argument("--model", required=True)
    p_run.add_argument("--work", required=True)
    p_run.add_argument("--effort", default=None)
    p_run.add_argument("--timeout", type=int, default=120)
    p_run.add_argument("--confirm-live-budget", action="store_true")
    p_run.add_argument("--test-harness", action="store_true")
    p_run.add_argument("--json", action="store_true")

    p_probe = sub.add_parser("probe", help="Record no-model runtime version probe in data_root")
    p_probe.add_argument("--provider", required=True, choices=["antigravity-cli", "codex"])
    p_probe.add_argument("--approved-by", default="owner")
    p_probe.add_argument("--test-harness", action="store_true")
    p_probe.add_argument("--json", action="store_true")

    p_auth = sub.add_parser("project-authorize", help="Owner-authorize one project and optional 1-launch budget")
    p_auth.add_argument("--project", required=True)
    p_auth.add_argument("--provider", required=True, choices=["antigravity-cli", "codex"])
    p_auth.add_argument("--model", action="append", required=True)
    p_auth.add_argument("--grant-launches", type=int, default=0)
    p_auth.add_argument("--auth-mode", choices=["chatgpt_oauth", "api_key", "third_party_provider"])
    p_auth.add_argument("--enable-verify-plan", action="store_true")
    p_auth.add_argument("--test-harness", action="store_true")
    p_auth.add_argument("--json", action="store_true")

    p_qs = sub.add_parser("quickstart", help="One-time setup: Host Trust + pin-sync + runtime probe")
    p_qs.add_argument("--provider", default="antigravity-cli", choices=["antigravity-cli", "codex"])
    p_qs.add_argument("--yes", action="store_true")
    p_qs.add_argument("--test-harness", action="store_true")
    p_qs.add_argument("--json", action="store_true")

    p_lease = sub.add_parser("lease", help="Manage Ed25519-signed owner session leases")
    lease_sub = p_lease.add_subparsers(dest="lease_cmd", required=True)
    p_lg = lease_sub.add_parser("grant", help="Grant a time-bounded project lease")
    p_lg.add_argument("--project", required=True)
    p_lg.add_argument("--provider", default="antigravity-cli", choices=["antigravity-cli", "codex"])
    p_lg.add_argument("--hours", type=int, default=8)
    p_lg.add_argument("--test-harness", action="store_true")
    p_lg.add_argument("--json", action="store_true")
    p_ls = lease_sub.add_parser("status", help="List leases (read-only)")
    p_ls.add_argument("--json", action="store_true")
    p_lr = lease_sub.add_parser("revoke", help="Revoke lease(s)")
    p_lr.add_argument("--project")
    p_lr.add_argument("--test-harness", action="store_true")
    p_lr.add_argument("--json", action="store_true")

    p_tr = sub.add_parser("trust-root", help="Manage permanent signed trust-root directories")
    tr_sub = p_tr.add_subparsers(dest="trust_root_cmd", required=True)
    p_tr_add = tr_sub.add_parser("add", help="Trust a parent directory permanently (TTY required)")
    p_tr_add.add_argument("dir", help="Parent directory to trust (all non-symlink subprojects inherit)")
    p_tr_add.add_argument("--provider", action="append", choices=["antigravity-cli", "codex"])
    p_tr_add.add_argument("--auto-allow-model", action="append")
    p_tr_add.add_argument("--daily-limit", type=int, default=50)
    p_tr_add.add_argument("--no-tier0", action="store_true")
    p_tr_add.add_argument("--no-tier1", action="store_true")
    p_tr_add.add_argument("--test-harness", action="store_true")
    p_tr_add.add_argument("--json", action="store_true")
    p_tr_list = tr_sub.add_parser("list", help="List configured trust roots (read-only)")
    p_tr_list.add_argument("--json", action="store_true")
    p_tr_rm = tr_sub.add_parser("remove", help="Remove a trust root (TTY required)")
    p_tr_rm.add_argument("dir", nargs="?", default=None)
    p_tr_rm.add_argument("--all", action="store_true")
    p_tr_rm.add_argument("--test-harness", action="store_true")
    p_tr_rm.add_argument("--json", action="store_true")

    p_exec = sub.add_parser("run", help="Run a real task on a project using signed session lease")
    p_exec.add_argument("--project", required=True)
    p_exec.add_argument("--prompt", default=None)
    p_exec.add_argument("--prompt-file", default=None)
    p_exec.add_argument("--prompt-stdin", action="store_true")
    p_exec.add_argument("--expected-artifact", action="append", required=True)
    p_exec.add_argument("--input", action="append")
    p_exec.add_argument("--from-git-diff", nargs="?", const="AUTO", default=None,
                        help="Auto-stage git changed files and local header/interface deps (optional base ref)")
    p_exec.add_argument("--max-diff-files", type=int, default=24)
    p_exec.add_argument("--max-diff-bytes", type=int, default=524288)
    p_exec.add_argument("--no-diff-deps", action="store_true")
    p_exec.add_argument("--provider", default="antigravity-cli", choices=["auto", "antigravity-cli", "codex"])
    p_exec.add_argument("--model", default="gemini-4-hydrogen-medium")
    p_exec.add_argument("--task-kind", default="coding")
    p_exec.add_argument("--risk", default="low", choices=["low", "medium", "high", "critical"])
    p_exec.add_argument("--effort", default=None)
    p_exec.add_argument("--grant-launches", type=int, default=10)
    p_exec.add_argument("--hours", type=int, default=8)
    p_exec.add_argument("--timeout", type=int, default=180)
    p_exec.add_argument("--yes", action="store_true")
    p_exec.add_argument("--test-harness", action="store_true")
    p_exec.add_argument("--json", action="store_true")

    p_auth = sub.add_parser("authorize", help="Authorize a project and issue a signed lease in one step (0 model requests)")
    p_auth.add_argument("--project", required=True)
    p_auth.add_argument("--provider", default="antigravity-cli", choices=["antigravity-cli", "codex"])
    p_auth.add_argument("--model", default="gemini-4-hydrogen-medium")
    p_auth.add_argument("--grant-launches", type=int, default=10)
    p_auth.add_argument("--hours", type=int, default=8)
    p_auth.add_argument("--timeout", type=int, default=180)
    p_auth.add_argument("--yes", action="store_true")
    p_auth.add_argument("--test-harness", action="store_true")
    p_auth.add_argument("--json", action="store_true")

    p_wf = sub.add_parser("workflow-run", help="Execute dual-model Antigravity workflow (implement -> verify -> review -> optional repair)")
    p_wf.add_argument("--project", required=True)
    p_wf.add_argument("--prompt", default=None)
    p_wf.add_argument("--prompt-file", default=None)
    p_wf.add_argument("--prompt-stdin", action="store_true")
    p_wf.add_argument("--review-only", action="store_true",
                      help="Skip Stage 1 implement and run optional verify + Stage 3 independent review directly")
    p_wf.add_argument("--review-prompt-file", default=None,
                      help="Custom review prompt file for Stage 3 independent review")
    p_wf.add_argument("--expected-artifact", action="append", default=None)
    p_wf.add_argument("--input", action="append")
    p_wf.add_argument("--from-git-diff", nargs="?", const="AUTO", default=None,
                      help="Auto-stage git changed files and local header/interface deps (optional base ref)")
    p_wf.add_argument("--max-diff-files", type=int, default=24)
    p_wf.add_argument("--max-diff-bytes", type=int, default=524288)
    p_wf.add_argument("--no-diff-deps", action="store_true")
    p_wf.add_argument("--review-input", action="append")
    p_wf.add_argument("--review-artifact", default="outputs/review_report.md")
    p_wf.add_argument("--verify-cmd", default=None)
    p_wf.add_argument("--verify-timeout", type=int, default=120)
    p_wf.add_argument("--auto-repair", action="store_true")
    p_wf.add_argument("--provider", default="antigravity-cli", choices=["auto", "antigravity-cli", "codex"])
    p_wf.add_argument("--implement-model", default="gemini-4-hydrogen-medium")
    p_wf.add_argument("--review-model", default="claude-sonnet-5-5-medium")
    p_wf.add_argument("--task-kind", default="coding")
    p_wf.add_argument("--risk", default="low", choices=["low", "medium", "high", "critical"])
    p_wf.add_argument("--escalation-threshold", type=int, default=2)
    p_wf.add_argument("--max-rework-rounds", type=int, default=3)
    p_wf.add_argument("--effort", default=None)
    p_wf.add_argument("--grant-launches", type=int, default=10)
    p_wf.add_argument("--hours", type=int, default=8)
    p_wf.add_argument("--timeout", type=int, default=180)
    p_wf.add_argument("--yes", action="store_true")
    p_wf.add_argument("--test-harness", action="store_true")
    p_wf.add_argument("--json", action="store_true")

    p_budget = sub.add_parser("budget", help="Inspect or reconcile project quota reservations")
    budget_sub = p_budget.add_subparsers(dest="budget_cmd", required=True)
    p_bs = budget_sub.add_parser("status", help="Inspect project quota snapshot (read-only)")
    p_bs.add_argument("--project", required=True)
    p_bs.add_argument("--json", action="store_true")
    p_br = budget_sub.add_parser("reconcile", help="Idempotently settle stuck RESERVED/UNCERTAIN reservations")
    p_br.add_argument("--project", required=True)
    p_br.add_argument("--provider", default=None, choices=["antigravity-cli", "codex"])
    p_br.add_argument("--outcome", default="released", choices=["released", "consumed"])
    p_br.add_argument("--evidence", default="cli budget reconcile")
    p_br.add_argument("--stale-after-seconds", type=float, default=0.0)
    p_br.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            out = cmd_doctor(args)
        elif args.command == "trust" and args.trust_cmd == "init":
            out = cmd_trust_init(args)
        elif args.command == "pin-sync":
            out = cmd_pin_sync(args)
        elif args.command == "probe":
            out = cmd_probe(args)
        elif args.command == "project-authorize":
            out = cmd_project_authorize(args)
        elif args.command == "quickstart":
            out = cmd_quickstart(args)
        elif args.command == "lease":
            out = cmd_lease(args)
        elif args.command == "trust-root":
            out = cmd_trust_root(args)
        elif args.command == "authorize":
            out = cmd_authorize(args)
        elif args.command == "run":
            out = cmd_run(args)
        elif args.command == "workflow-run":
            out = cmd_workflow_run(args)
        elif args.command == "budget":
            out = cmd_budget(args)
        elif args.command == "verify-plan":
            out = cmd_verify_plan(args)
        elif args.command == "verify-check":
            args.effort = args.effort if args.effort is not None else ("low" if args.provider == "codex" else None)
            out = verification.inspect(Path(args.work).resolve(), args.provider, args.model, args.effort)
        elif args.command == "verify-run":
            args.effort = args.effort if args.effort is not None else ("low" if args.provider == "codex" else None)
            out = cmd_verify_run(args)
        else:
            parser.error("unknown command")
            return 2
    except Exception as exc:
        err = {"ok": False, "error": type(exc).__name__, "detail": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.command == "verify-check" and out["blockers"]:
        return 2
    if args.command in ("verify-run", "run") and out.get("status") != "RESULT_READY":
        return 1
    if args.command == "workflow-run" and out.get("status") != "SUCCEEDED":
        return 1
    if out.get("ok") is False:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
