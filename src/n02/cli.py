# -*- coding: utf-8 -*-
"""N02 command surface. Reached through the existing ``agenthub-admin.cmd``.

State-changing: ``task-scan`` (writes the ledger and rejection sidecars),
``task-approve`` / ``task-reject`` / ``task-run`` / ``task-reconcile``.
Read-only: ``task-list`` / ``task-show`` / ``task-status`` / ``task-result`` /
``task-export`` / ``task-doctor`` / ``task-history``.

``task-ledger-migrate`` is the only command that may add the additive history
schema to an existing ledger; it plans by default, backs up before applying and
can restore a verified backup.  Neither command approves, runs or replays
anything.

``task-approve`` refuses to run without a real console (stdin is a TTY) and
requires the exact confirmation phrase.  A TTY is an interaction check that
prevents accidental or piped approval; it is NOT a security boundary against
another program running as the same Windows account with arbitrary shell
access.  Nothing here accepts a "yes" flag.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow ``python src/n02/cli.py``
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "n02"

from n02 import approval, config as n02config, controller, intake, protocol  # noqa: E402
from n02.store import StoreError, open_store  # noqa: E402

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2


def _print(value, as_json: bool) -> None:
    if as_json:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
        return
    for line in _human(value):
        print(line)


def _human(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return ["  " + json.dumps(item, ensure_ascii=False) for item in value]
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                lines.append("%s: %s" % (key, json.dumps(item, ensure_ascii=False)))
            else:
                lines.append("%s: %s" % (key, item))
        return lines
    return [str(value)]


def cmd_scan(args, cfg) -> int:
    store = open_store(cfg.ledger)
    try:
        result = intake.scan(cfg, store)
    finally:
        store.close()
    _print(result, args.json)
    return EXIT_OK


def cmd_list(args, cfg) -> int:
    store = open_store(cfg.ledger)
    try:
        result = store.list_tasks(state=args.state, limit=args.limit)
    finally:
        store.close()
    if not args.json:
        print("counts=%s" % json.dumps(result["counts"], sort_keys=True))
        for task in result["tasks"]:
            print("%-26s %-11s %-22s %s" % (task["task_id"], task["state"],
                                            task["project_id"], task["goal"][:46]))
        return EXIT_OK
    _print(result, True)
    return EXIT_OK


def cmd_show(args, cfg) -> int:
    store = open_store(cfg.ledger)
    try:
        task = store.task(args.task_id)
        events = store.events(args.task_id, 40)
    finally:
        store.close()
    payload = {"task": task, "events": events}
    _print(payload, args.json)
    return EXIT_OK


def cmd_status(args, cfg) -> int:
    store = open_store(cfg.ledger)
    try:
        task = store.task(args.task_id)
        check = approval.check_executable(cfg, store, args.task_id)
        events = store.events(args.task_id, 10)
    finally:
        store.close()
    from agenthub_task_center.lifecycle import next_step
    _print({"task": task, "executable": check, "events": events,
            "context": _usage_context(cfg), "next_step": next_step(check.get("code") or "UNKNOWN")}, args.json)
    return EXIT_OK if check.get("ok") or task["state"] in ("SUCCEEDED", "FAILED", "REJECTED",
                                                           "INVALIDATED") else EXIT_OK


def _usage_context(cfg) -> dict:
    """Local diagnostic context, never a provider credential or authorization."""
    return {"app_root": str(Path(__file__).resolve().parents[2]),
            "data_root": str(Path(cfg.data_root).resolve()),
            "ledger": str(Path(cfg.ledger).resolve())}


def _confirmed_approval(persisted: dict, expected_digest: str) -> dict:
    # A separate legitimate runner may already have advanced APPROVED to
    # RUNNING (or a terminal state). The durable receipt is the same bound
    # approval digest, not an assumption that the task is still waiting.
    if not expected_digest or persisted.get("approval_digest") != expected_digest:
        raise StoreError("APPROVAL_READBACK_MISMATCH", "approval could not be confirmed in this ledger")
    return persisted


def _approval_display(task: dict, preview: dict, cfg) -> list[str]:
    """Every approval-relevant field, in full and without truncation."""
    context = _usage_context(cfg)
    lines = [
        "",
        "N02 本地任务审批",
        "  当前安装     : %s" % context["app_root"],
        "  数据根       : %s" % context["data_root"],
        "  任务账本     : %s" % context["ledger"],
        "  任务号       : %s" % task["task_id"],
        "  工程         : %s" % task["project_id"],
        "  工程身份     : sha256=%s" % task["project_identity"],
        "  目标         : %s" % task["goal"],
        "  约束         :",
    ]
    lines += ["    - %s" % item for item in task["constraints"]] or ["    - (none declared)"]
    lines += ["  允许文件     :"]
    for item in task["allowed_files"]:
        lines.append("    - %s  bytes=%s  sha256=%s"
                     % (item["path"], item.get("size", "?"), item["sha256"]))
    lines += [
        "  预期产物     : %s" % (", ".join(task["expected_artifacts"]) or "(none declared)"),
        "  所需能力     : %s" % ", ".join(task["required_capabilities"]),
        "  Worker       : %s" % task["preferred_worker"],
        "  预算         : %s" % json.dumps(task["budget"], sort_keys=True),
        "  客户端       : %s" % cfg.submitter,
        "  内容哈希     : %s" % task["content_sha256"],
        "  草稿文件哈希 : %s" % task["file_sha256"],
        "  草稿到期     : %s" % task["expires_at"],
        "  审批有效期   : %s" % preview["expires_at"],
        "  审批账户     : %s" % preview["approved_by"],
        "  Controller   : %s" % preview["controller_contract"],
        "  审批摘要     : %s" % preview["approval_digest"],
        "",
    ]
    if task.get("mode") == "WORKFLOW":
        workflow = task.get("workflow") or {}
        lines += [
            "  执行模式     : WORKFLOW（本地批准选择固定模板）",
            "  工程标识     : %s" % task.get("engineering_id"),
            "  任务键       : %s" % task.get("task_key"),
            "  输入摘要     : %s" % task.get("input_digest"),
            "  策略摘要     : %s" % task.get("policy_digest"),
            "  模板         : %s（%s）" % (task.get("template"), workflow.get("verification_level")),
            "  需求号       : %s" % (workflow.get("requirement_id") or "-"),
            "  写入范围     : %s" % (", ".join(workflow.get("owned_files") or []) or "(none)"),
            "  接口约定     : %s" % (workflow.get("interface") or "-"),
            "  风险         : %s / %s" % (workflow.get("risk"), workflow.get("kind")),
            "",
            "  说明: 该模板只在合成工程的独立副本中运行 Local 测试和虚拟假 Worker；",
            "       不启动在线模型、不修改预算、不自动 push。",
            "",
        ]
    lines += [
        "确认短语: %s" % preview["confirmation_phrase"],
        "TTY 仅代表交互式终端：它防止误触和管道输入，不宣称能抵御同账户任意 Shell 权限的程序。",
        "",
    ]
    return lines


def cmd_approve(args, cfg) -> int:
    if not sys.stdin.isatty():
        print("REFUSED: task-approve requires a real console (stdin is not a TTY).", file=sys.stderr)
        print("Open a local terminal, run agenthub-admin.cmd task-approve %s and type the phrase."
              % args.task_id, file=sys.stderr)
        return EXIT_REFUSED
    store = open_store(cfg.ledger)
    try:
        task = store.task(args.task_id)
        preview = approval.preview(cfg, store, args.task_id,
                                   expires_seconds=args.expires_seconds)
        for line in _approval_display(task, preview, cfg):
            print(line)
        try:
            typed = input("逐字输入上面的确认短语（直接回车取消）> ")
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return EXIT_REFUSED
        if typed.strip() != preview["confirmation_phrase"]:
            print("短语不一致，已取消。")
            return EXIT_REFUSED
        result = approval.approve(
            cfg, store, args.task_id,
            approved_by=preview["approved_by"],
            expires_at=preview["expires_at"],
            expected_digest=preview["approval_digest"],
            console="win32-console TTY host=%s" % os.environ.get("COMPUTERNAME", "?"))
        persisted = _confirmed_approval(store.task(args.task_id), result["approval_digest"])
        print("approved: %s  state=%s  expires_at=%s"
              % (result["task"]["task_id"], persisted["state"], result["expires_at"]))
        print("approval_digest=%s" % result["approval_digest"])
        print("context=%s" % json.dumps(_usage_context(cfg), ensure_ascii=False))
        print("审批已写入上方账本；等待器结束或普通停止不会延长有效期。恢复/迁移可能撤销执行资格。")
        if args.json:
            _print(result, True)
        return EXIT_OK
    finally:
        store.close()


def cmd_reject(args, cfg) -> int:
    if not sys.stdin.isatty():
        raise PermissionError("task rejection requires a real local TTY")
    store = open_store(cfg.ledger)
    try:
        result = approval.reject(cfg, store, args.task_id, reason=args.reason)
    finally:
        store.close()
    print("rejected: %s  state=%s  reason=%s"
          % (result["task"]["task_id"], result["task"]["state"], result["reason"]))
    return EXIT_OK


def cmd_run(args, cfg) -> int:
    store = open_store(cfg.ledger)
    try:
        task_row = store.task(args.task_id)
        if task_row:
            pid = str(task_row.get("project_id") or "")
            if pid.startswith("s03-") or pid == "v030-demo":
                from agenthub_projects import grants as s03_grants
                s03_id = pid[4:].replace("-", "_") if pid.startswith("s03-") else pid
                access = s03_grants.check_access(s03_id, need="read")
                if not access.get("allowed"):
                    print("%s: %s" % (access.get("code", "S03_GRANT_REVOKED"),
                                      access.get("reason", "S03 授权无效")),
                          file=sys.stderr)
                    return EXIT_REFUSED
        bundle = controller.execute(cfg, store, args.task_id)
    except (controller.ControllerError, StoreError, protocol.DraftError) as exc:
        code = getattr(exc, "code", "ERROR")
        print("%s: %s" % (code, getattr(exc, "message", str(exc))), file=sys.stderr)
        return EXIT_REFUSED
    finally:
        store.close()
    if args.json:
        _print({k: v for k, v in bundle.items() if k != "steps"}, True)
    else:
        print("status=%s  controller=%s  plan=%s" % (bundle["status"], bundle["controller_status"],
                                                     bundle["plan_id"]))
        print("artifacts=%d  result=%s" % (len(bundle["artifacts"]), bundle.get("result_rel_path")))
        for item in bundle["artifacts"]:
            print("  %-18s %s  %s" % (item["step_id"], item["sha256"][:16], item["name"]))
    return EXIT_OK if bundle["status"] == "SUCCEEDED" else EXIT_REFUSED


def cmd_reconcile(args, cfg) -> int:
    """Close a crashed RUNNING task as UNCERTAIN. Explicit local console only."""
    if not sys.stdin.isatty():
        print("REFUSED: task-reconcile requires a real console (stdin is not a TTY).",
              file=sys.stderr)
        return EXIT_REFUSED
    store = open_store(cfg.ledger)
    try:
        task = store.task(args.task_id)
        if task["state"] != "RUNNING":
            print("REFUSED: task %s is %s, not RUNNING; nothing to reconcile."
                  % (args.task_id, task["state"]), file=sys.stderr)
            return EXIT_REFUSED
        print("")
        print("N02 崩溃/中断任务对账（只关闭为 UNCERTAIN，绝不重放）")
        print("  任务号       : %s" % task["task_id"])
        print("  工程         : %s" % task["project_id"])
        print("  目标         : %s" % task["goal"])
        print("  当前状态     : %s" % task["state"])
        print("  开始时间     : %s" % task.get("execution_started_at"))
        print("  计划         : %s" % task.get("plan_id"))
        print("  计划哈希     : %s" % task.get("plan_sha256"))
        print("  审批摘要     : %s" % task.get("approval_digest"))
        print("  原因         : %s" % args.reason)
        print("")
        phrase = "RECONCILE %s" % task["task_id"]
        print("确认短语: %s" % phrase)
        try:
            typed = input("逐字输入上面的确认短语（直接回车取消）> ")
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return EXIT_REFUSED
        if typed.strip() != phrase:
            print("短语不一致，已取消。")
            return EXIT_REFUSED
        row = store.mark_uncertain(task["task_id"], reason=args.reason,
                                   controller_status="LOCAL_RECONCILE_UNCERTAIN")
        print("reconciled: %s  state=%s  replay=FORBIDDEN"
              % (row["task_id"], row["state"]))
        if args.json:
            _print(store.view(row), True)
        return EXIT_OK
    finally:
        store.close()


def _read_slice(path: Path, offset: int, max_bytes: int) -> dict:
    data = path.read_bytes()
    start = max(0, min(offset, len(data)))
    end = min(start + max(1, max_bytes), len(data))
    while end > start and end < len(data) and (data[end] & 0xC0) == 0x80:
        end -= 1
    return {"offset": start, "returned_bytes": end - start, "total_bytes": len(data),
            "truncated": end < len(data), "sha256": protocol.sha256_bytes(data),
            "text": data[start:end].decode("utf-8", errors="replace")}


def cmd_result(args, cfg) -> int:
    store = open_store(cfg.ledger)
    try:
        task = store.task(args.task_id)
    finally:
        store.close()
    rel = task.get("result_rel_path")
    if not rel:
        print("NO_RESULT: %s has no exported result yet (state=%s)"
              % (args.task_id, task["state"]), file=sys.stderr)
        return EXIT_REFUSED
    path = cfg.outbox / args.task_id / rel
    if not path.is_file():
        print("RESULT_FILE_MISSING: %s" % path, file=sys.stderr)
        return EXIT_REFUSED
    chunk = _read_slice(path, args.offset, args.max_bytes)
    envelope_rel = task.get("export_rel_path")
    envelope_path = str(cfg.outbox / args.task_id / envelope_rel) if envelope_rel else None
    payload = {"task_id": args.task_id, "status": task["state"],
               "envelope": envelope_path,
               "envelope_sha256": task.get("export_sha256"), **chunk}
    if args.json:
        _print(payload, True)
    else:
        print("task=%s state=%s bytes=%d/%d sha256=%s"
              % (args.task_id, task["state"], chunk["returned_bytes"], chunk["total_bytes"],
                 chunk["sha256"]))
        if chunk["truncated"]:
            print("-- truncated; next offset=%d --" % (chunk["offset"] + chunk["returned_bytes"]))
        print(chunk["text"])
    return EXIT_OK


def cmd_export(args, cfg) -> int:
    try:
        result = controller.verify_export(cfg, args.task_id)
    except controller.ControllerError as exc:
        print("%s: %s" % (exc.code, exc.message), file=sys.stderr)
        return EXIT_REFUSED
    _print(result, args.json)
    return EXIT_OK if result["ok"] else EXIT_REFUSED


def cmd_templates(args, cfg) -> int:
    if not getattr(cfg, "workflow_enabled", False):
        print("WORKFLOW_DISABLED: workflow_bridge.enabled is false", file=sys.stderr)
        return EXIT_REFUSED
    from n04_workflows import policy  # noqa: E402
    doc = {
        "schema": "agenthub.taskbridge.template-list/1",
        "default_mode": "L0",
        "selectable": list(policy.SELECTABLE),
        "templates": {name: dict(policy.CONTRACTS[name], digest=policy.template_digest(name))
                      for name in policy.SELECTABLE},
        "rules": {
            "remote_may_select": True,
            "remote_may_approve": False,
            "remote_may_run": False,
            "requires_local_approval": True,
            "fake_workers_only": True,
            "online_models": False,
            "auto_budget_change": False,
            "auto_push": False,
        },
    }
    _print(doc, args.json)
    return EXIT_OK


def cmd_index(args, cfg) -> int:
    if not getattr(cfg, "workflow_enabled", False):
        print("WORKFLOW_DISABLED: workflow_bridge.enabled is false", file=sys.stderr)
        return EXIT_REFUSED
    from n041_bridge import index  # noqa: E402
    store = open_store(cfg.ledger)
    try:
        doc = index.build(cfg, store)
    finally:
        store.close()
    _print(doc, args.json)
    return EXIT_OK


def cmd_repair(args, cfg) -> int:
    """Targeted repair of one failed workflow step, local console only."""
    if not sys.stdin.isatty():
        print("REFUSED: task-repair requires a real console (stdin is not a TTY).",
              file=sys.stderr)
        return EXIT_REFUSED
    store = open_store(cfg.ledger)
    try:
        task = store.task(args.task_id)
        check = approval.check_repair(cfg, store, args.task_id)
        if not check.get("ok"):
            print("%s: %s" % (check.get("code"), check.get("detail")), file=sys.stderr)
            return EXIT_REFUSED
        print("")
        print("N02 工作流失败步骤定向修复（不新增预算、不自动 push）")
        print("  任务号       : %s" % task["task_id"])
        print("  模板         : %s" % task.get("template"))
        print("  目标         : %s" % task["goal"])
        print("  失败步骤     : %s" % args.step_id)
        print("  修复策略     : %s" % args.policy)
        print("  审批摘要     : %s" % task.get("approval_digest"))
        print("")
        phrase = "REPAIR %s %s" % (task["task_id"], args.step_id)
        print("确认短语: %s" % phrase)
        try:
            typed = input("逐字输入上面的确认短语（直接回车取消）> ")
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return EXIT_REFUSED
        if typed.strip() != phrase:
            print("短语不一致，已取消。")
            return EXIT_REFUSED
        from n041_bridge import repair as repair_mod  # noqa: E402
        bundle = repair_mod.repair(cfg, store, args.task_id, step_id=args.step_id,
                                   policy=args.policy, reason=args.reason)
        print("status=%s  controller=%s  plan=%s"
              % (bundle["status"], bundle["controller_status"], bundle["plan_id"]))
        print("artifacts=%d  result=%s"
              % (len(bundle["artifacts"]), bundle.get("result_rel_path")))
        if args.json:
            _print(bundle, True)
        return EXIT_OK if bundle["status"] == "SUCCEEDED" else EXIT_REFUSED
    finally:
        store.close()


def _history_reader(cfg):
    """Import AE04's read-only query layer without adding engine imports."""
    tree = str(getattr(cfg, "tree", "") or "")
    if tree and tree not in sys.path:
        sys.path.insert(0, tree)
    from agenthub_task_center import n02_history  # noqa: E402
    return n02_history


def cmd_history(args, cfg) -> int:
    """Read-only execution history for one task (current state vs attempts)."""
    if not args.task_id and not args.attempt and not args.diff:
        print("task-history needs a task_id (or --attempt <id> / --diff A,B)",
              file=sys.stderr)
        return EXIT_USAGE
    reader = _history_reader(cfg)

    class _Source:
        ledger = str(cfg.ledger)

    source = _Source()
    if args.attempt:
        doc = reader.attempt(source, args.attempt)
    elif args.diff:
        pair = str(args.diff).split(",")
        if len(pair) != 2 or not all(pair):
            print("DIFF_ARGUMENT: --diff expects <attempt-a>,<attempt-b>", file=sys.stderr)
            return EXIT_USAGE
        doc = reader.diff(source, pair[0].strip(), pair[1].strip())
    elif args.failure:
        doc = reader.failure(source, args.task_id)
    elif args.timeline:
        doc = reader.timeline(source, args.task_id, limit=args.limit)
    else:
        doc = reader.task_history(source, args.task_id, limit=args.limit)
    _print(doc, args.json)
    if args.json:
        return EXIT_OK if doc.get("ok") else EXIT_REFUSED
    if not doc.get("ok"):
        print("%s: %s" % (doc.get("code"), doc.get("detail")), file=sys.stderr)
        return EXIT_REFUSED
    print("task=%s  state=%s  history=%s  attempts=%d"
          % (doc.get("task_id"), (doc.get("current") or {}).get("state"),
             doc.get("history_state"), len(doc.get("attempts") or [])))
    for item in doc.get("attempts") or []:
        print("  #%s %-9s %-9s %s@%s  env=%s  artifacts=%s"
              % (item.get("ordinal"), item.get("outcome"), item.get("state"),
                 item.get("runtime_version"), item.get("build_id"),
                 item.get("environment_class"), item.get("artifact_count")))
    return EXIT_OK


def cmd_ledger_migrate(args, cfg) -> int:
    """Plan, apply or roll back the additive history schema on a ledger copy."""
    from . import history_migrate  # noqa: E402

    target = Path(args.db) if args.db else Path(cfg.ledger)
    try:
        if args.rollback:
            receipt = history_migrate.rollback(
                target, args.rollback,
                expected_sha256=args.expect_sha256,
                keep_current=not args.no_keep)
            print("ROLLED_BACK: %s" % target)
            _print(receipt, args.json)
            return EXIT_OK if receipt.get("ok") else EXIT_REFUSED
        if args.apply:
            receipt = history_migrate.apply(
                target, backup_dir=args.backup_dir or str(Path(target).parent / "backups"),
                tool="AE04")
            if receipt.get("result") == "ALREADY_CURRENT":
                print("ALREADY_CURRENT: %s is at v%d, no bytes written"
                      % (target, receipt["after"]["sqlite_user_version"]))
            else:
                print("MIGRATED: %s -> v%d  backup=%s"
                      % (target, receipt["after"]["sqlite_user_version"],
                         (receipt.get("backup") or {}).get("path")))
            _print(receipt, args.json)
            return EXIT_OK if receipt.get("ok") else EXIT_REFUSED
        report = history_migrate.plan(target)
        if not args.json:
            print("DRY RUN (no bytes written): %s" % target)
            print("  state=%s  version=%d  required=%s"
                  % (report["state"], report["sqlite_user_version"],
                     report["migration_required"]))
            for action in report["actions"]:
                print("  - %s %s" % (action.get("action"),
                                     action.get("names") or action.get("why") or ""))
            print("  apply with: task-ledger-migrate --apply "
                  "--backup-dir <dir>")
        _print(report, args.json)
        return EXIT_OK if report.get("ok") else EXIT_REFUSED
    except history_migrate.MigrationError as exc:
        print("%s: %s" % (exc.code, exc.message), file=sys.stderr)
        return EXIT_REFUSED


def cmd_doctor(args, cfg) -> int:
    store = open_store(cfg.ledger)
    try:
        stats = store.stats()
        integrity = store.db.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        store.close()
    engine_agenthub = cfg.engine / "agenthub.py"
    l01_clients = []
    try:
        if str(cfg.tree) not in sys.path:
            sys.path.insert(0, str(cfg.tree))
        from l01 import capabilities as l01caps  # noqa: E402
        l01_clients = list(l01caps.CLIENTS)
        l01_note = "read from the frozen L01 capability registry"
    except Exception as exc:  # pragma: no cover - registry is optional evidence
        l01_note = "L01 registry unavailable: %s" % exc
    report = {
        "schema": "agenthub.n02.doctor/1",
        "workspace": str(cfg.workspace),
        "controller_tree": str(cfg.tree),
        "controller_entry_sha256": protocol.sha256_file(engine_agenthub),
        "controller_contract": protocol.CONTROLLER_CONTRACT,
        "python": str(cfg.python),
        "ledger": str(cfg.ledger),
        "ledger_integrity": integrity,
        "states": stats["counts"],
        "projects": {pid: str(root) for pid, root in cfg.projects.items()},
        "destinations": intake.describe_destinations(cfg),
        "submitter": cfg.submitter,
        "approval": {"default_expiry_seconds": cfg.default_expiry,
                     "max_expiry_seconds": cfg.max_expiry,
                     "console_required": True, "flag_override": False,
                     "tty_semantics": "interaction check only; not a security boundary against "
                                      "same-account arbitrary shell access",
                     "same_account_shell_bypasses_console_gate": True},
        "task_scan": {"pure_read_only": False,
                      "writes": ["ledger:tasks/RECEIVED", "ledger:rejects",
                                 "inbox/rejected sidecar JSON files"],
                      "note": "task-scan never approves or executes; it does write ledger state."},
        "execution": {"local_only": True, "model_launches": 0,
                      "worker_queue": False, "lease": False, "auto_replay": False},
        "chatgpt": {"rdc_file_read": "capability only",
                    "agenthub_mcp_tools": "NONE",
                    "may_approve": False, "may_execute": False},
        "l01": {"registry_clients": l01_clients, "note": l01_note,
                "chatgpt_is_l01_client": ("chatgpt" in l01_clients
                                          or "chatgpt-rdc" in l01_clients),
                "applicable_to_this_handoff": False,
                "boundary": "L01 gates online model clients only; this handoff runs the "
                            "Local adapter and never asks L01 for a send permission."},
        "l04": {"handoff_schema": protocol.HANDOFF_SCHEMA,
                "history_copied": False, "anti_recursion": {"planning_depth": 1}},
        "workflow_bridge": {
            "enabled": bool(getattr(cfg, "workflow_enabled", False)),
            "n04_root": str(getattr(cfg, "n04_root", "")),
            "engineering_dir": str(getattr(cfg, "workflow_root", "")),
            "templates": list(getattr(cfg, "workflow_templates", [])),
            "default_mode": "L0",
            "template_selection": "remote draft -> local approval",
            "fake_workers_only": True,
            "online_models": False,
            "auto_approval": False,
            "auto_budget_change": False,
            "auto_push": False,
            "uncertain_replay": False,
            "result_index": "outbox/RESULT_INDEX.json (read-only for remote)",
        },
    }
    ok = (integrity == "ok"
          and cfg.python.is_file()
          and engine_agenthub.is_file())
    report["ok"] = ok
    _print(report, args.json)
    if not args.json:
        print("\nDOCTOR: %s" % ("PASS" if ok else "FAIL"))
    return EXIT_OK if ok else EXIT_REFUSED


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="n02", description="AgentHub N02 remote task intake")
    cli.add_argument("--json", action="store_true", help="machine-readable output")
    cli.add_argument("--config", default=None,
                     help="alternate n02.json (defaults to config/n02.json)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="machine-readable output")
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("task-scan", parents=[common],
                   help="validate drafts in the inbound folder and record ledger state").set_defaults(func=cmd_scan)
    p = sub.add_parser("task-list", parents=[common], help="list received tasks")
    p.add_argument("--state"); p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("task-show", parents=[common], help="show one task and its events")
    p.add_argument("task_id"); p.set_defaults(func=cmd_show)
    p = sub.add_parser("task-status", parents=[common], help="show state and whether it may run")
    p.add_argument("task_id"); p.set_defaults(func=cmd_status)
    p = sub.add_parser("task-approve", parents=[common],
                       help="approve one draft in a real console")
    p.add_argument("task_id"); p.add_argument("--expires-seconds", type=int, default=None)
    p.set_defaults(func=cmd_approve)
    p = sub.add_parser("task-reject", parents=[common],
                       help="reject one draft in a real console")
    p.add_argument("task_id"); p.add_argument("--reason", default="local rejection")
    p.set_defaults(func=cmd_reject)
    p = sub.add_parser("task-run", parents=[common],
                       help="execute one approved task through the Controller")
    p.add_argument("task_id"); p.set_defaults(func=cmd_run)
    p = sub.add_parser("task-reconcile", parents=[common],
                       help="close a crashed RUNNING task as UNCERTAIN in a real console")
    p.add_argument("task_id"); p.add_argument("--reason", default="local crash reconciliation")
    p.set_defaults(func=cmd_reconcile)
    p = sub.add_parser("task-result", parents=[common],
                       help="read a bounded slice of the exported result")
    p.add_argument("task_id"); p.add_argument("--offset", type=int, default=0)
    p.add_argument("--max-bytes", type=int, default=65536)
    p.set_defaults(func=cmd_result)
    p = sub.add_parser("task-export", parents=[common], help="re-verify every exported hash")
    p.add_argument("task_id"); p.set_defaults(func=cmd_export)
    p = sub.add_parser("task-repair", parents=[common],
                       help="targeted repair of one failed workflow step (local console)")
    p.add_argument("task_id"); p.add_argument("--step", dest="step_id", required=True)
    p.add_argument("--policy", choices=["retry", "restore-payload"], default="retry")
    p.add_argument("--reason", default="targeted local repair")
    p.set_defaults(func=cmd_repair)
    p = sub.add_parser("task-history", parents=[common],
                       help="read-only execution history: current state vs attempts")
    p.add_argument("task_id", nargs="?")
    p.add_argument("--attempt", default=None, help="show one attempt by id")
    p.add_argument("--diff", default=None, metavar="A,B",
                   help="field diff between two attempts of one task")
    p.add_argument("--failure", action="store_true", help="why the latest attempt failed")
    p.add_argument("--timeline", action="store_true", help="lifecycle timeline only")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_history)
    p = sub.add_parser("task-ledger-migrate", parents=[common],
                       help="plan/apply/rollback the additive history schema")
    p.add_argument("--db", default=None, help="ledger file (defaults to the configured one)")
    p.add_argument("--apply", action="store_true", help="migrate one ledger copy (writes)")
    p.add_argument("--backup-dir", default=None)
    p.add_argument("--rollback", default=None, metavar="BACKUP",
                   help="restore a verified backup over the ledger")
    p.add_argument("--expect-sha256", default=None)
    p.add_argument("--no-keep", action="store_true",
                   help="do not keep a pre-rollback copy of the current ledger")
    p.set_defaults(func=cmd_ledger_migrate)
    sub.add_parser("task-templates", parents=[common],
                   help="list locally selectable workflow templates").set_defaults(
                       func=cmd_templates)
    sub.add_parser("task-index", parents=[common],
                   help="read-only result index for remote consumers").set_defaults(
                       func=cmd_index)
    sub.add_parser("task-doctor", parents=[common],
                   help="self-check").set_defaults(func=cmd_doctor)
    return cli


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        cfg = n02config.load(Path(args.config) if args.config else None)
    except n02config.ConfigError as exc:
        print("%s: %s" % (exc.code, exc.message), file=sys.stderr)
        return EXIT_USAGE
    try:
        return args.func(args, cfg)
    except StoreError as exc:
        print("%s: %s" % (exc.code, exc.message), file=sys.stderr)
        return EXIT_REFUSED
    except sqlite3.Error as exc:
        print("LEDGER_ERROR: %s" % exc, file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
