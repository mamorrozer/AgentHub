"""Operator setup wizard & bounded verification CLI for real Gemini / Codex workers.

Subcommands:
* ``doctor``       Read-only audit of Host Trust, DPAPI KeyProvider, OS isolation
                   backends, toolchain discovery/pins, auth status, and quota.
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
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / "src"), str(ROOT / "client_integration" / "src"),
           str(ROOT / "antigravity" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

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
                (ROOT / "client_integration" / "configs" / "clients.json").read_text(encoding="utf-8")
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
    login_info: dict[str, Any] = {"auth_status": "UNKNOWN", "auth_method": "UNKNOWN"}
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
            login = ext_discovery.run([exe, "login", "status"], timeout=10)
            login_info = ext_discovery.parse_codex_auth_status(
                login.get("exit_code"),
                (login.get("stdout") or "") + "\n" + (login.get("stderr") or ""),
            )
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
        from agenthub_ext import config as ext_cfg
        worker_proj = str(policy_doc.get("default_project") or "agenthub")
        codex_gate = ext_cfg.codex_gate(policy_doc, worker_proj)
        budgets: dict[str, Any] = {}
        try:
            from personal import quota
            snap = quota.snapshot(proj)
            if isinstance(snap, dict) and isinstance(snap.get("budgets"), dict):
                budgets = {
                    "antigravity-cli": snap["budgets"].get("antigravity-cli"),
                    "codex": snap["budgets"].get("codex"),
                }
            else:
                budgets = snap
        except Exception as exc:
            budgets = {"error": str(exc)}
        project_status = {
            "project": str(proj),
            "policy_file": str(policy_file),
            "codex_gate": {
                "eligible": codex_gate["eligible"],
                "reasons": codex_gate["reasons"],
            },
            "budgets": budgets,
        }

    next_steps: list[str] = []
    if not trust.get("ok"):
        next_steps.append(
            "Provision Host Trust: provider-setup.cmd trust init --profile local-owner "
            "--yes-ack LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX"
        )
    if agy["installed"] and not agy["pin_ok"]:
        next_steps.append("Sync Antigravity pin: provider-setup.cmd pin-sync --provider antigravity-cli")
    if codex["installed"] and not codex["pin_ok"]:
        next_steps.append("Sync Codex pin: provider-setup.cmd pin-sync --provider codex")
    if codex["installed"] and codex["auth_status"] != "LOGGED_IN":
        next_steps.append("Log in to Codex CLI locally: codex login")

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
            auth_mode = (
                "api_key" if codex.get("auth_method") == "api_key"
                else "chatgpt_oauth"
            )
            path = save_provider_override("codex", {
                "executable": codex["executable"],
                "executable_sha256": codex["sha256"],
                "auth_mode": auth_mode,
            })
            updated["codex"] = {
                "executable": codex["executable"],
                "sha256": codex["sha256"],
                "auth_mode": auth_mode,
                "saved_to": str(path),
            }
        else:
            updated["codex"] = {"skipped": True, "reason": "CODEX_CLI_NOT_INSTALLED"}
    return {"schema": "agenthub.pin-sync/1", "updated": updated}


def cmd_verify_plan(args) -> dict[str, Any]:
    work = Path(args.work).resolve()
    (work / "src").mkdir(parents=True, exist_ok=True)
    (work / "tests").mkdir(parents=True, exist_ok=True)
    (work / ".agenthub_personal").mkdir(parents=True, exist_ok=True)

    (work / "src" / "sample_math.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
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
    policy_path = work / ".agenthub_personal" / "worker_policy.json"
    if not policy_path.is_file():
        atomic_write_json(policy_path, {
            "schema": "agenthub.external-workers.config/1",
            "default_project": "verify-sample",
            "defaults": {
                "codex": {
                    "enabled": False,
                    "subscription_status": "unknown",
                    "auth_mode": "chatgpt_oauth",
                    "sandbox": "workspace-write",
                    "timeout_seconds": 120,
                }
            },
            "projects": {
                "verify-sample": {
                    "project_id": str(work),
                    "preferred_clients": [args.provider, "local"],
                    "codex": {
                        "enabled": False,
                        "subscription_status": "unknown",
                        "sandbox": "workspace-write",
                        "timeout_seconds": 120,
                    },
                    "local": {"enabled": True},
                    "automatic_fallback": False,
                }
            },
        })

    runbook = [
        f"1. Inspect readiness: provider-setup.cmd doctor --project \"{work}\" --json",
        "2. Provision Host Trust (if not done): provider-setup.cmd trust init --profile local-owner "
        "--yes-ack LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
        f"3. Pin local binaries: provider-setup.cmd pin-sync --provider {args.provider}",
        f"4. Grant exactly 1 launch in TTY: agenthub-admin.cmd grant --project \"{work}\" "
        f"--client {args.provider} --bucket execute --amount 1",
        "5. If provider=codex, set enabled=true and subscription_status='available' (or auth_mode='api_key') "
        f"in \"{policy_path}\"",
        f"6. Execute 1 bounded launch: provider-setup.cmd verify-run --provider {args.provider} "
        f"--model {args.model} --work \"{work}\" --confirm-live-budget --json",
    ]
    plan = {
        "schema": "agenthub.provider-verify-plan/1",
        "provider": args.provider,
        "model": args.model,
        "work_dir": str(work),
        "policy_path": str(policy_path),
        "max_launches": 1,
        "retry": "FORBIDDEN",
        "live_call_made": False,
        "runbook": runbook,
    }
    atomic_write_json(work / "verify_plan.json", plan)
    return plan


def cmd_verify_run(args) -> dict[str, Any]:
    _require_interactive_console(args, "verify-run")
    if not args.confirm_live_budget:
        raise PermissionError("CONFIRM_LIVE_BUDGET_REQUIRED: pass --confirm-live-budget to authorize 1 launch")
    work = Path(args.work).resolve()
    if not work.is_dir():
        raise FileNotFoundError(f"verification workspace does not exist: {work}")

    trust = verify_host_trust(provider=args.provider)
    if not trust.get("ok"):
        return {
            "schema": "agenthub.provider-verify-report/1",
            "status": "BLOCKED",
            "reason_code": trust.get("code"),
            "detail": trust.get("detail"),
        }

    from personal.workers import bridge
    request = {
        "project": str(work),
        "task_id": "v05-verify-001",
        "leader_task_id": "v05-verify-001",
        "plan_id": "v05-verify-plan",
        "step_id": "verify-step-01",
        "run_id": f"v05-verify-{args.provider}",
        "attempt": 1,
        "attempt_id": "att-01",
        "agent": args.provider,
        "client_id": args.provider,
        "model": args.model,
        "reasoning_effort": args.effort,
        "role": "execute",
        "origin": "operator_verify_run",
        "entrypoint": "provider_cli",
        "prompt": "Read src/sample_math.py and write outputs/verify_note.txt containing only OK.",
        "inputs": ["src/sample_math.py"],
        "expected_artifacts": ["outputs/verify_note.txt"],
        "timeout_seconds": args.timeout,
    }
    result = bridge.execute_step(request)
    report = {
        "schema": "agenthub.provider-verify-report/1",
        "verified_at": utc_now(),
        "provider": args.provider,
        "requested_model": args.model,
        "reported_model": result.get("reported_model") or result.get("model_id") or "UNKNOWN",
        "status": result.get("status"),
        "reason_code": result.get("reason_code"),
        "reason_detail": result.get("reason_detail") or result.get("error"),
        "usage": result.get("usage"),
        "artifacts": result.get("artifacts") or [],
        "stdout_sha256": result.get("stdout_sha256"),
        "stderr_sha256": result.get("stderr_sha256"),
        "tree_empty": result.get("tree_empty"),
        "trust_profile": trust.get("trust_profile"),
        "isolation_claim": trust.get("isolation_claim"),
        "host_key_id": trust.get("host_key_id"),
    }
    atomic_write_json(work / "verification_report.json", report)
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

    p_run = sub.add_parser("verify-run", help="Execute 1 bounded verification launch")
    p_run.add_argument("--provider", required=True, choices=["antigravity-cli", "codex"])
    p_run.add_argument("--model", required=True)
    p_run.add_argument("--work", required=True)
    p_run.add_argument("--effort", default="low")
    p_run.add_argument("--timeout", type=int, default=120)
    p_run.add_argument("--confirm-live-budget", action="store_true")
    p_run.add_argument("--test-harness", action="store_true")
    p_run.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            out = cmd_doctor(args)
        elif args.command == "trust" and args.trust_cmd == "init":
            out = cmd_trust_init(args)
        elif args.command == "pin-sync":
            out = cmd_pin_sync(args)
        elif args.command == "verify-plan":
            out = cmd_verify_plan(args)
        elif args.command == "verify-run":
            out = cmd_verify_run(args)
        else:
            parser.error("unknown command")
            return 2
    except Exception as exc:
        err = {"ok": False, "error": type(exc).__name__, "detail": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.command == "verify-run" and out.get("status") != "RESULT_READY":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
