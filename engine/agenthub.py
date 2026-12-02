#!/usr/bin/env python3
"""AgentHub v0.3.2 project CLI; storage and scheduling remain in PlanRunner."""
from __future__ import annotations

import sys
if sys.version_info < (3, 10):
    sys.stderr.write('{"error":{"code":"PYTHON_VERSION_UNSUPPORTED","minimum":"3.10","actual":"%d.%d.%d"}}\n' % sys.version_info[:3])
    raise SystemExit(2)

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import shutil
import sys
import uuid

from adapters.doubao_cli import DoubaoAdapter
from adapters.client_integration import registry
from local_project_handler import register
from plan_handlers import sha256_file, write_json
from plan_model import PlanError, load_plan, validate_plan
from plan_runner import PlanRunner
from os_identity.errors import A6Error
from plan_store import (acquire_plan_lease, connect as plan_connect, release_plan_lease)

VERSION = "0.3.3-r3-work-candidate"
HERE = Path(__file__).resolve().parent


class LocalOnlyAdapter:
    adapter_id = "local-deterministic"
    is_mock_adapter = False
    requires_dispatch_authority = False
    l1_parallel_capable = False

    def gate_cli_artifact(self, task, budget=None):
        return False, "MODEL_EXECUTION_DISABLED", "Select an explicitly configured adapter", {}


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def configuration(project):
    path = Path(project).resolve() / ".agenthub" / "config.json"
    if not path.is_file():
        raise PlanError("Project not initialized; run init first")
    config = read(path)
    if config.get("schema") != "agenthub.project/1":
        raise PlanError("Unsupported project configuration")
    return path, config


def save_configuration(path, config):
    write_json(path, config)


@contextmanager
def remediation_lease(runner):
    """Reuse the existing scheduler lease to serialize bounded child creation."""
    conn = plan_connect(runner.plan_state_db)
    token = "manual-remediation-" + uuid.uuid4().hex
    lease = None
    try:
        lease = acquire_plan_lease(conn, runner.spec.plan_id, token, 60)
        yield
    finally:
        if lease:
            release_plan_lease(conn, runner.spec.plan_id, token, lease["epoch"])
        conn.close()


def make_plan(project, plan_id, *, parent=None):
    """Snapshot declared synthetic inputs into a new independent plan and budget."""
    if not isinstance(plan_id, str) or not re.fullmatch(r"P-[A-Z0-9][A-Z0-9-]{2,30}", plan_id):
        raise PlanError("Invalid plan ID; expected P-... with uppercase letters, digits and hyphens")
    base = project / "plans" / plan_id
    if base.exists():
        raise PlanError("Plan already exists; refusing to overwrite evidence")
    inputs = base / "inputs"
    inputs.mkdir(parents=True)
    names = ("requirement.md", "pricing.py", "test_pricing.py")
    records = []
    for name in names:
        source = project / ("src" if name.endswith(".py") else "") / name
        if not source.is_file():
            raise PlanError("Missing project input: %s" % source)
        shutil.copyfile(source, inputs / name)
        records.append({"path": "inputs/" + name, "sha256": sha256_file(inputs / name)})
    md = ("# AgentHub synthetic software project\n\nplan_id: %s\nplan_version: 1.0.0\n\n"
          "Validate a synthetic pricing module with pinned inputs. L0 testing is not "
          "independent Agent review. Model launch budget is zero.\n" % plan_id)
    (base / "PLAN.md").write_text(md, encoding="utf-8", newline="\n")
    steps = []
    for i, (handler, task_type, output_schema, files) in enumerate((
        ("requirement_intake", "requirement_analysis", "requirement_intake/v1", records[:1]),
        ("synthetic_fixture_check", "test_case_validation", "synthetic_fixture_check/v1", records),
        ("requirement_intake", "requirement_analysis", "requirement_intake/v1", records[:1]),
    ), 1):
        sid = "STEP-%02d" % i
        steps.append({"step_id": sid, "seq": i, "task_id": plan_id + "." + sid,
                      "execution_mode": "LOCAL_DETERMINISTIC", "route_level": "L0",
                      "task_type": task_type, "handler": handler, "input_files": files,
                      "objective": "Verify declared synthetic software inputs with fixed L0 handler",
                      "output_schema": output_schema, "acceptance_checks": [],
                      "dependencies": [] if i == 1 else ["STEP-%02d" % (i - 1)], "model_profile": None,
                      "budget": {"max_launches": 0, "timeout_seconds": 30},
                      "escalation_conditions": ["UNCERTAIN must be reconciled; never replay"]})
    payload = {"plan_id": plan_id, "plan_version": "1.0.0",
               "objective": "Validate synthetic pricing software and collect bounded review evidence",
               "data_class": "SYNTHETIC_TEXT", "plan_md": "PLAN.md",
               "plan_md_sha256": sha256_file(base / "PLAN.md"),
               "budget": {"total_launches": 0, "per_step_max_launches": 1,
                          "max_timeout_seconds": 30},
               # Names are audit labels only, never an authentication basis.
               # The runner's own leader ("codex-leader") is removed: a system
               # cannot be its own independent reviewer (ADR-002/003).
               "acceptance_authority": ["user", "independent-reviewer"],
               "steps": steps}
    if parent:
        payload["remediation"] = parent
    write_json(base / "PLAN.json", payload)
    validate_plan(load_plan(base / "PLAN.json"))
    return base / "PLAN.json"


def initialize(args):
    project = Path(args.project).resolve()
    if project.exists() and any(project.iterdir()):
        raise PlanError("init requires an empty directory; no existing project files overwritten")
    project.mkdir(parents=True, exist_ok=True)
    (project / "src").mkdir()
    (project / "requirement.md").write_text(
        "# Synthetic pricing module\n\n"
        "REQ-01 Calculate total as unit_price multiplied by quantity.\n"
        "REQ-02 Quantity must be an integer between zero and one hundred inclusive.\n"
        "REQ-03 Reject negative prices and invalid quantities using ValueError.\n\n"
        "[AMBIGUITY] REQ-01: Currency rounding is unspecified; pilot uses integer cents.\n",
        encoding="utf-8")
    (project / "src" / "pricing.py").write_text(
        '"""Synthetic integer-cent pricing example."""\n'
        'def total(unit_price, quantity):\n'
        '    if type(quantity) is not int or not 0 <= quantity <= 100 or unit_price < 0:\n'
        '        raise ValueError("invalid price or quantity")\n'
        '    return unit_price * quantity\n', encoding="utf-8")
    (project / "src" / "test_pricing.py").write_text(
        'import unittest\nfrom pricing import total\n\n'
        'class PricingTests(unittest.TestCase):\n'
        '    def test_normal(self): self.assertEqual(total(125, 3), 375)\n'
        '    def test_boundaries(self):\n'
        '        self.assertEqual(total(125, 0), 0)\n'
        '        self.assertEqual(total(125, 100), 12500)\n'
        '    def test_invalid(self):\n'
        '        for price, quantity in [(125, -1), (125, 101), (-1, 1), (125, True)]:\n'
        '            with self.assertRaises(ValueError): total(price, quantity)\n', encoding="utf-8")
    plan = make_plan(project, "P-SOFTWARE-01")
    config = {"schema": "agenthub.project/1", "version": VERSION,
              "active_plan": str(plan.relative_to(project)), "adapter": "local",
              "models_path": None, "adapter_config": None,
              "max_remediations": 1, "data_policy": "SYNTHETIC_ONLY_UNTIL_OS_ISOLATION",
              "created_at": now()}
    save_configuration(project / ".agenthub" / "config.json", config)
    return {"status": "INITIALIZED", "project": str(project), "plan": str(plan),
            "model_launch_budget": 0, "os_isolation": "NOT_VERIFIED"}


def runner_for(project, config):
    plan_path = Path(config["active_plan"])
    if not plan_path.is_absolute():
        plan_path = project / plan_path
    adapter_name = config.get("adapter", "local")
    if adapter_name == "local":
        adapter = LocalOnlyAdapter()
    elif adapter_name == "doubao-cli":
        adapter_config = config.get("adapter_config")
        if not adapter_config:
            raise PlanError("doubao-cli requires an explicit adapter_config and existing allowance")
        adapter = DoubaoAdapter(str(project / adapter_config))
    elif adapter_name == "opencode-cli":
        from adapters.opencode_plan import OpenCodePlanAdapter
        adapter_config = config.get("adapter_config")
        if not adapter_config:
            raise PlanError("opencode-cli requires an explicit adapter_config and existing allowance")
        adapter = OpenCodePlanAdapter(str(project / adapter_config))
    else:
        raise PlanError("Adapter requires an approved PlanRunner adapter integration: %s" % adapter_name)
    models = config.get("models_path")
    return PlanRunner(load_plan(plan_path), root=project / ".agenthub", adapter=adapter,
                      models_path=str(project / models) if models else None)


def doctor(project, config):
    runner = runner_for(project, config)
    report = {"phase": "doctor", "version": VERSION, "project": str(project),
              "python": sys.version.split()[0], "python_executable": sys.executable,
              "clients": {}, "model_availability": "NOT_VERIFIED_NO_MODEL_REQUEST",
              "os_isolation": "NOT_VERIFIED", "policy": config["data_policy"],
              "plan": runner.dry_run(), "model_launches": 0}
    for name, adapter in registry({}).items():
        try:
            report["clients"][name] = {"discovery": adapter.discover(),
                                       "health": adapter.health_check()}
        except (ValueError, OSError) as exc:
            report["clients"][name] = {"status": "NOT_VERIFIED", "reason": str(exc)}
    for client, executable in (("codex", "codex"), ("opencode-cli", "opencode"),
                               ("doubao-cli", "doubao"), ("workbuddy-gui", "workbuddy")):
        report["clients"].setdefault(client, {})["path_discovery"] = {
            "executable": shutil.which(executable), "model_available": "NOT_VERIFIED"}
    report["clients"]["workbuddy-manual"] = {
        "status": "MANUAL_REQUIRED", "automatic_dispatch": False,
        "entrypoint": "tools/workbuddy_handoff.py", "completion": "REVIEW_REQUIRED_AFTER_IMPORT",
        "official_api_terminal_event": "NOT_AVAILABLE"}
    report["status"] = "LOCAL_READY" if config.get("adapter") == "local" else "CHECK_GATES"
    return report


def bound_step(runner, step_id):
    status = runner.status()
    row = next((s for s in status["steps"] if s["step_id"] == step_id), None)
    if row is None:
        raise PlanError("Step has no execution state")
    if row.get("artifact_path"):
        row["artifact_binding"] = runner.verify_step_artifact(row)
    return row


def review(args, project, config):
    runner = runner_for(project, config)
    if args.action == "list":
        return {"status": "REVIEW_QUEUE", "steps": [s for s in runner.status()["steps"]
                if s["status"] == "COMPLETED_REVIEW_REQUIRED"]}
    if not args.step or not args.by or not args.reason:
        raise PlanError("Review action requires --step, --by and --reason")
    row = bound_step(runner, args.step)
    if args.action in ("human-accept", "human-reject"):
        return runner.human_review_step(args.step, args.by, args.reason,
                                        "ACCEPT" if args.action == "human-accept" else "REJECT", args.evidence)
    if args.action == "accept":
        # A6.1-R2: the CLI is a production runtime. It must enter through the
        # production entry, which is BLOCKED in this stage; it must never fall
        # back to the legacy TEST_ONLY projection path.
        from trust_boundary import require_production_entry
        try:
            require_production_entry(runner)
        except A6Error as exc:
            raise PlanError("ACCEPTANCE_BLOCKED [%s]: %s"
                            % (exc.code, exc.message)) from exc
        return runner.accept_step(args.step, args.by, args.reason, args.evidence)
    if args.action == "reject":
        method = getattr(runner, "reject_step", None)
        if not callable(method):
            raise PlanError("Integrated PlanRunner reject_step API is required")
        return method(args.step, args.by, args.reason, args.evidence)
    if args.action == "retry":
        if runner.spec.raw.get("remediation"):
            raise PlanError("Remediation attempt limit is one; retry is forbidden")
        if row.get("review_status") == "REJECTED" or row.get("error_code") == "CONTENT_REJECTED":
            raise PlanError("Content rejection requires a separate bounded remediation plan")
        return runner.retry_step(args.step, args.by, args.reason)
    if args.action == "remediate":
        if row["status"] != "FAILED" or row.get("review_status") != "REJECTED":
            raise PlanError("Remediation requires an explicitly rejected result")
        # Independent plan budget and an immutable parent link; no implicit model launch.
        # The parent link is in PLAN.json, and the existing PlanStore remains execution authority.
        if args.budget != 0:
            raise PlanError("Bundled software remediation is L0; model budget must be zero")
        parent = runner.spec.plan_id
        if runner.spec.raw.get("remediation"):
            raise PlanError("Remediation nesting is forbidden; max one independent correction plan")
        # Defect binding: a remediation must name the exact findings from the
        # signed rejection credential; the list is stored in the immutable
        # parent link and is re-checked against the accept credential later.
        finding_ids = []
        if args.evidence:
            rejection = read(args.evidence)
            if not isinstance(rejection, dict):
                raise PlanError("Remediation requires a JSON rejection credential")
            finding_ids = [str(x).strip() for x in (rejection.get("finding_ids") or [])
                           if isinstance(x, str) and x.strip()]
        if not finding_ids:
            raise PlanError("Remediation requires signed rejection evidence with finding_ids")
        with remediation_lease(runner):
            children = []
            for path in (project / "plans").glob("*/PLAN.json"):
                if (read(path).get("remediation") or {}).get("parent_plan_id") == parent:
                    children.append(path)
            if len(children) >= min(1, int(config.get("max_remediations", 1))):
                raise PlanError("Independent remediation count exhausted; no automatic replay")
            child_id = "P-FIX-" + uuid.uuid4().hex[:12].upper()
            parent_link = {
                "parent_plan_id": parent,
                "parent_plan_sha256": runner.spec.fingerprint,
                "parent_step_id": args.step,
                "parent_run_id": row["run_id"],
                "artifact_sha256": row["artifact_sha256"],  # before-remediation hash
                "binding_finding_ids": finding_ids,
                "requires_run_and_fresh_review": True,
                "requested_by": args.by, "reason": args.reason, "max_attempts": 1,
                "independent_model_launch_budget": 0, "created_at": now(),
                "note": ("finding_ids + before/after artifact hashes are consumed by "
                         "PlanRunner.accept_step/AcceptanceAuthority, not merely recorded"),
            }
            plan = make_plan(project, child_id, parent=parent_link)
            config["active_plan"] = str(plan.relative_to(project))
            save_configuration(project / ".agenthub" / "config.json", config)
        return {"status": "REMEDIATION_PLAN_CREATED", "plan": str(plan),
                "model_launch_budget": 0, "requires_run_and_fresh_review": True}
    raise PlanError("Unsupported review action")


def reconcile(args, runner):
    if args.action == "inspect":
        return {"status": "NO_REPLAY", "execution": runner.status(),
                "instruction": "Use orphan recovery, existing-run revalidation or evidenced budget settlement"}
    if not args.step or not args.by or not args.reason:
        raise PlanError("Reconciliation requires --step, --by and --reason")
    if args.action == "recover-orphan":
        return runner.recover_orphaned_step(args.step, args.by, args.reason)
    if args.action == "revalidate":
        if not args.run_id:
            raise PlanError("Existing-run revalidation requires --run-id")
        return runner.revalidate_run(args.step, args.run_id, args.by, args.reason)
    if args.action == "budget":
        if not args.attempt_id or not args.run_id or not args.evidence or args.started is None:
            raise PlanError("Budget settlement requires --attempt-id --run-id --evidence --started")
        evidence = read(args.evidence)
        return runner.reconcile_budget(args.step, attempt_id=args.attempt_id, run_id=args.run_id,
                                       started=args.started == "yes", by=args.by, reason=args.reason,
                                       evidence=evidence, pid=args.pid)
    raise PlanError("Unsupported reconciliation action")


def parser():
    cli = argparse.ArgumentParser(description="AgentHub v0.3.3-r3 work-candidate entrypoint")
    cli.add_argument("--version", action="version", version=VERSION)
    cli.add_argument("--project", default=os.getcwd(), help="Project directory")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Initialize an empty independent synthetic software project")
    commands.add_parser("doctor", help="Read-only availability checks; never launch a model")
    plan = commands.add_parser("plan", help="Validate active plan or load an existing plan")
    choice = plan.add_mutually_exclusive_group()
    choice.add_argument("--load")
    choice.add_argument("--create", action="store_true", help="Snapshot synthetic workspace into a new L0 plan")
    plan.add_argument("--id", default=None, help="New plan ID (P-...)")
    for name in ("dry-run", "run", "status", "export"):
        commands.add_parser(name)
    rev = commands.add_parser("review")
    rev.add_argument("--action", choices=("list", "accept", "reject", "retry", "remediate", "human-accept", "human-reject"), default="list")
    rev.add_argument("--step"); rev.add_argument("--by"); rev.add_argument("--reason")
    rev.add_argument("--evidence"); rev.add_argument("--budget", type=int, default=0)
    rec = commands.add_parser("reconcile")
    rec.add_argument("--action", choices=("inspect", "recover-orphan", "revalidate", "budget"), default="inspect")
    for name in ("step", "by", "reason", "attempt-id", "run-id", "evidence"):
        rec.add_argument("--" + name)
    rec.add_argument("--started", choices=("yes", "no")); rec.add_argument("--pid", type=int)
    return cli


def execute(args):
    register()
    if args.command == "init":
        return initialize(args)
    project = Path(args.project).resolve()
    config_path, config = configuration(project)
    if args.command == "plan" and args.create:
        plan_id = args.id or "P-SOFTWARE-" + uuid.uuid4().hex[:8].upper()
        path = make_plan(project, plan_id)
        config["active_plan"] = str(path.relative_to(project))
        save_configuration(config_path, config)
    if args.command == "plan" and args.load:
        loaded = Path(args.load).resolve()
        validate_plan(load_plan(loaded))
        config["active_plan"] = str(loaded)
        save_configuration(config_path, config)
    if args.command == "doctor":
        return doctor(project, config)
    if args.command == "review":
        return review(args, project, config)
    runner = runner_for(project, config)
    if args.command in ("plan", "dry-run"):
        return runner.dry_run()
    if args.command == "run":
        return runner.execute()
    if args.command == "status":
        return runner.status()
    if args.command == "reconcile":
        return reconcile(args, runner)
    if args.command == "export":
        result = runner.export()
        result["entrypoint"] = {"version": VERSION, "configured_adapter": config.get("adapter"),
                                "execution_scope": "LOCAL_DETERMINISTIC" if config.get("adapter") == "local" else "AUTHORIZED_ADAPTER",
                                "actual_agent_collaboration": "NOT_RUN" if config.get("adapter") == "local" else "REQUIRES_EXTERNAL_EVIDENCE",
                                "os_isolation": "NOT_VERIFIED"}
        target = project / "reports" / (runner.spec.plan_id + ".json")
        write_json(target, result)
        shutil.copyfile(Path(runner.plan_dir) / "PLAN_RESULT.md", target.with_suffix(".md"))
        return {"status": "EXPORTED", "json": str(target), "markdown": str(target.with_suffix(".md")),
                "report_sha256": sha256_file(target), "execution_status": result.get("status")}
    raise PlanError("Unknown command")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = execute(args)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        status = str(result.get("status", ""))
        return 2 if args.command == "run" and status in ("FAILED", "PARTIAL_BLOCKED", "PARTIAL_UNCERTAIN") else 0
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "ERROR", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
