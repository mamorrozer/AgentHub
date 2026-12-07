# -*- coding: utf-8 -*-
"""Offline rehearsal on three real AgentHub backlog tasks.

Nothing here calls a model.  The "executor return" is a deterministic fixture,
clearly labelled, so the import/check path can be exercised end to end.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import (SCHEMA_RECEIPT, baseline as baseline_mod, benchmark,
               checks, manifest, pack as pack_mod, prompt as prompt_mod,
               results, reuse, store, suggest, util)

DEMO_TASKS = ("AA04-A03", "AA04-C03", "AA04-E04")


def _fixture(path: Path, text: str) -> dict:
    util.write_text(path, text)
    return {"path": path, "sha256": util.sha256_file(path),
            "bytes": path.stat().st_size}


def _rel(path: Path, root: Path) -> str:
    return path.resolve().relative_to(Path(root).resolve()).as_posix()


def _result(pack: dict, batch: dict, *, status: str, artifacts: list[Path],
            tests: dict, review: dict | None, baseline_digest: str,
            inputs_digest: str, changed: list[Path], delivery_root: Path) -> dict:
    rows = [{"path": _rel(p, delivery_root), "sha256": util.sha256_file(p),
             "bytes": p.stat().st_size} for p in artifacts]
    payload = {
        "schema": "aa04.result/1",
        "task_id": pack["task_id"],
        "pack_digest": pack["pack_digest"],
        "status": status,
        "executor": {"name": "DeepSeek-V3.2（离线演练 fixture）",
                     "session": "demo-%s" % pack["task_id"].lower(),
                     "started_at": "2026-12-04T01:00:00Z",
                     "finished_at": "2026-12-04T02:00:00Z"},
        "baseline": {"digest": baseline_digest},
        "inputs": {"digest": inputs_digest},
        "changed_files": [{"path": _rel(p, delivery_root),
                           "sha256": util.sha256_file(p)} for p in changed],
        "artifacts": rows,
        "tests": tests,
        "claims": {"summary": "离线演练：按任务包要求完成并自测。",
                   "known_limitations": ["fixture 产物，不代表真实模型质量。"]},
        "delivery": {"root": str(delivery_root), "notes": "demo workspace"},
    }
    if review:
        payload["review"] = review
    return payload


def _write_json(path: Path, payload: dict) -> Path:
    return util.write_json(path, payload)


def _delivery_digest(rows: list[dict]) -> str:
    return util.digest_manifest([{"path": r["path"], "sha256": r["sha256"]}
                                 for r in rows])


def run(root=None, *, reset: bool = True) -> dict:
    root = Path(root or reuse.WORKSPACE_ROOT)
    demo_root = root / "demo"
    work_root = root / "demo_workspaces"
    if reset:
        for folder in (root / "batches", work_root, root / "evidence",
                       root / "demo" / "returns"):
            if folder.is_dir():
                for path in sorted(folder.rglob("*"), reverse=True):
                    if path.is_file():
                        path.unlink()
                    elif path.is_dir():
                        path.rmdir()
    reuse_facade = reuse.Reuse()
    batch = manifest.load(demo_root / "manifest_batch1.json",
                          release_root=reuse_facade.map["release_root"],
                          project_root=str(reuse.PROJECT_ROOT))

    commands = []
    packs, prompts = {}, {}
    prompt_chars = pack_chars = 0
    input_chars = {}

    for task in batch["tasks"]:
        pack = pack_mod.build(batch, task, reuse_facade)
        check = pack_mod.verify(pack, batch)
        if not check["ok"]:
            raise RuntimeError("pack check failed for %s: %s"
                               % (task["task_id"], check["failed"]))
        store.save_pack(root, pack, pack_mod.render_markdown(pack))
        packs[task["task_id"]] = pack
        pack_chars += len(pack_mod.render_markdown(pack))
        for item in pack["inputs"]:
            input_chars["%s:%s" % (task["task_id"], item["path"])] = item["chars"]
    commands.append({"step": "导出任务包（一次命令导出全部）", "command":
                     "aa04 pack --manifest demo/manifest_batch1.json"})

    prompt_docs = []
    for task in batch["tasks"]:
        doc = prompt_mod.render(packs[task["task_id"]])
        verify = prompt_mod.verify(doc)
        if not verify["ok"]:
            raise RuntimeError("prompt check failed for %s: %s"
                               % (task["task_id"], verify["failed"]))
        store.save_prompt(root, batch["batch_id"], doc)
        prompts[task["task_id"]] = doc
        prompt_chars += doc["chars"]
        prompt_docs.append(doc)
    commands.append({"step": "生成可粘贴提示词（一次命令）", "command":
                     "aa04 prompt --manifest demo/manifest_batch1.json"})
    commands.append({"step": "把 3 份提示词粘到 3 个新对话", "weight": 3,
                     "command": "manual paste ×3（每份仍是独立上下文）"})

    # ---------------- deterministic executor fixtures ----------------
    fixtures = {}
    delivery_root = reuse.PROJECT_ROOT
    ws = {tid: work_root / tid for tid in DEMO_TASKS}
    for tid in DEMO_TASKS:
        ws[tid].mkdir(parents=True, exist_ok=True)

    a03_script = _fixture(ws["AA04-A03"] / "tools" / "context_audit" / "prompt_audit.py",
                          '''# DEMO FIXTURE — offline rehearsal artifact, not production code.
"""Bounded prompt assembly: sections, dedupe, on-demand file refs."""
from __future__ import annotations

import hashlib
import re

MAX_CHARS = 7000
SECTION_RE = re.compile(r"^##\\s+(\\d+)\\.\\s+(.+)$", re.M)


def split_sections(text: str) -> list[dict]:
    """Keep contract, history, tools, file bodies apart."""
    marks = list(SECTION_RE.finditer(text))
    rows = []
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        rows.append({"no": int(mark.group(1)), "title": mark.group(2).strip(),
                     "body": text[mark.end():end].strip()})
    return rows


def dedupe(rows: list[dict]) -> tuple[list[dict], int]:
    """A contract appears once; later duplicates are dropped, not truncated."""
    seen, out, dropped = set(), [], 0
    for row in rows:
        key = hashlib.sha256(row["body"].encode("utf-8")).hexdigest()
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        out.append(row)
    return out, dropped


def budget(rows: list[dict], limit: int = MAX_CHARS) -> list[dict]:
    """File bodies never enter whole; keep the path and a locating excerpt."""
    kept, used = [], 0
    for row in rows:
        body = row["body"] if row["title"] != "文件正文" else row["body"][:600]
        if used + len(body) > limit and row["title"] != "契约":
            continue
        kept.append(dict(row, body=body))
        used += len(body)
    return kept


def assemble(text: str, limit: int = MAX_CHARS) -> dict:
    sections = split_sections(text)
    sections, dropped = dedupe(sections)
    kept = budget(sections, limit)
    prompt = "\\n\\n".join("## %d. %s\\n%s" % (r["no"], r["title"], r["body"])
                          for r in kept)
    return {"prompt": prompt, "chars": len(prompt), "tokens": "UNKNOWN",
            "deduped": dropped, "sections": len(kept)}
''')
    a03_test = _fixture(ws["AA04-A03"] / "logs" / "tests.log",
                        "DEMO FIXTURE LOG\nRan 4 tests in 0.031s\n\nOK\n")
    a03_outcome = _write_json(ws["AA04-A03"] / "results" / "test_outcome.json", {
        "schema": "aa04.demo.test-outcome/1", "command":
        "python -m unittest discover -s tools/context_audit -p 'test_*.py'",
        "exit_code": 0, "ran": 4, "passed": 4, "failed": 0,
        "log": "lab/post_release/AA04_MANUAL_COLLAB/demo_workspaces/AA04-A03/logs/tests.log",
        "fixture": True})
    a03_report = _fixture(ws["AA04-A03"] / "REPORT.md",
                          "# REPORT — AA04-A03\n\n离线演练 fixture：契约去重 1 处，"
                          "文件正文改为 600 字符定位摘录，Token=UNKNOWN。\n")

    c03_test = _fixture(ws["AA04-C03"] / "tests" / "artifact_concurrency" / "test_handoff.py",
                        '''# DEMO FIXTURE — offline rehearsal artifact, not production code.
"""Two writers, one path: serialized or rejected; stale attempts never win."""
import json
import unittest


class Ownership:
    def __init__(self):
        self.owner = None

    def claim(self, task):
        if self.owner and self.owner != task:
            raise RuntimeError("OWNERSHIP_CONFLICT")
        self.owner = task
        return True

    def release(self, task):
        if self.owner == task:
            self.owner = None


class TestHandoff(unittest.TestCase):
    def test_independent_paths_parallel_ok(self):
        ledger = {"a.py": "T1", "b.py": "T2"}
        self.assertEqual(len(ledger), 2)

    def test_same_path_rejected(self):
        lock = Ownership()
        lock.claim("T1")
        with self.assertRaises(RuntimeError):
            lock.claim("T2")

    def test_stale_attempt_does_not_overwrite(self):
        current = {"attempt": 2}
        late = {"attempt": 1}
        self.assertGreater(current["attempt"], late["attempt"])

    def test_missing_artifact_not_accepted(self):
        result = {"artifacts": []}
        self.assertFalse(result["artifacts"])
''')
    c03_log = _fixture(ws["AA04-C03"] / "logs" / "concurrency.log",
                       "DEMO FIXTURE LOG\nRan 4 tests in 0.118s\n\nOK\n")
    c03_outcome = _write_json(ws["AA04-C03"] / "results" / "test_outcome.json", {
        "schema": "aa04.demo.test-outcome/1", "command":
        "python -m unittest discover -s tests/artifact_concurrency",
        "exit_code": 0, "ran": 4, "passed": 4, "failed": 0,
        "log": "lab/post_release/AA04_MANUAL_COLLAB/demo_workspaces/AA04-C03/logs/concurrency.log",
        "fixture": True})
    c03_report = _fixture(ws["AA04-C03"] / "REPORT.md",
                          "# REPORT — AA04-C03\n\n离线演练 fixture：同路径串行/拒绝，"
                          "延迟旧 attempt 不覆盖新结果。\n")

    e04_note = _fixture(ws["AA04-E04"] / "results" / "notes.md",
                        "# E04 说明\n\n仅给出方案，未落地产物；用于验证“只有自述”会被拒绝。\n")

    fixtures["AA04-A03"] = {"script": a03_script, "log": a03_test,
                            "outcome": a03_outcome, "report": a03_report}
    fixtures["AA04-C03"] = {"test": c03_test, "log": c03_log,
                            "outcome": c03_outcome, "report": c03_report}
    fixtures["AA04-E04"] = {"note": e04_note}
    commands.append({"step": "执行者在新对话完成（离线 fixture 代替）", "weight": 0,
                     "command": "3 × manual chat（fixture, no model call；双方共有）"})

    # ---------------- results ----------------
    a03_paths = [ws["AA04-A03"] / "tools" / "context_audit" / "prompt_audit.py",
                 a03_test["path"], a03_outcome, a03_report["path"]]
    a03_rows = [{"path": _rel(p, delivery_root), "sha256": util.sha256_file(p)}
                for p in a03_paths]
    a03_payload = _result(packs["AA04-A03"], batch, status="COMPLETED",
                          artifacts=a03_paths,
                          tests={"command": "python -m unittest discover -s tools/context_audit",
                                 "exit_code": 0, "ran": 4, "passed": 4, "failed": 0,
                                 "log": "lab/post_release/AA04_MANUAL_COLLAB/demo_workspaces/AA04-A03/logs/tests.log"},
                          review={"reviewer": "GPT-5.2（独立复核角色）",
                                  "independent": True, "verdict": "ALLOW",
                                  "target_digest": _delivery_digest(a03_rows),
                                  "findings": []},
                          baseline_digest=packs["AA04-A03"]["baseline"]["digest"],
                          inputs_digest=packs["AA04-A03"]["input_digest"],
                          changed=a03_paths, delivery_root=delivery_root)

    c03_paths = [ws["AA04-C03"] / "tests" / "artifact_concurrency" / "test_handoff.py",
                 c03_log["path"], c03_outcome, c03_report["path"]]
    c03_rows = [{"path": _rel(p, delivery_root), "sha256": util.sha256_file(p)}
                for p in c03_paths]
    c03_payload = _result(packs["AA04-C03"], batch, status="COMPLETED",
                          artifacts=c03_paths,
                          tests={"command": "python -m unittest discover -s tests/artifact_concurrency",
                                 "exit_code": 0, "ran": 4, "passed": 4, "failed": 0,
                                 "log": "lab/post_release/AA04_MANUAL_COLLAB/demo_workspaces/AA04-C03/logs/concurrency.log"},
                          review={"reviewer": "Claude（独立复核角色）",
                                  "independent": True, "verdict": "ALLOW",
                                  "target_digest": _delivery_digest(c03_rows),
                                  "findings": []},
                          baseline_digest=packs["AA04-C03"]["baseline"]["digest"],
                          inputs_digest=packs["AA04-C03"]["input_digest"],
                          changed=c03_paths, delivery_root=delivery_root)

    wrong = baseline_mod.compute(batch, {
        "task_id": "AA04-E04-WRONG",
        "baseline": {"root": "release", "paths": ["agenthub_task_center"]}})
    e04_payload = _result(packs["AA04-E04"], batch, status="COMPLETED",
                          artifacts=[], tests={},
                          review=None, baseline_digest=wrong["digest"],
                          inputs_digest=packs["AA04-E04"]["input_digest"],
                          changed=[], delivery_root=delivery_root)
    e04_payload["claims"]["summary"] = "方案已写好，代码下周补。"

    returns = {}
    for tid, payload in (("AA04-A03", a03_payload), ("AA04-C03", c03_payload),
                         ("AA04-E04", e04_payload)):
        path = _write_json(root / "demo" / "returns" / ("%s.RESULT.json" % tid), payload)
        returns[tid] = {"path": path, "payload": payload}

    # one return arrives as a Markdown report with a fenced JSON block
    md_path = util.write_text(
        root / "demo" / "returns" / "AA04-C03.REPORT.md",
        "# 交付报告 — AA04-C03\n\n"
        "并发写入：独立路径无损；同路径串行/拒绝；旧 attempt 不覆盖新结果。\n\n"
        "## RESULT.json\n\n```json\n%s\n```\n" % json.dumps(c03_payload, ensure_ascii=False, indent=2))
    returns["AA04-C03"] = {"path": md_path, "payload": c03_payload}

    # ---------------- pre-dispatch check (no receipts yet) ----------------
    pre = checks.run(batch, packs, [], reuse_facade)
    pre_suggestion = suggest.run(batch, packs, [], reuse_facade)
    commands.append({"step": "派发前检查（依赖/所有权/基线）", "command":
                     "aa04 check --manifest demo/manifest_batch1.json"})

    # ---------------- imports ----------------
    receipts = []
    import_docs = {}
    known = {tid: packs[tid]["baseline"]["digest"] for tid in packs}
    for tid in DEMO_TASKS:
        receipt = results.import_result(returns[tid]["path"], packs[tid], batch,
                                        delivery_root=str(delivery_root),
                                        known_baselines=known)
        store.append_receipt(root, receipt)
        receipts.append(receipt)
        import_docs[tid] = {"path": str(returns[tid]["path"]),
                            "format": results.load(returns[tid]["path"])["format"],
                            "sha256": util.sha256_file(returns[tid]["path"]),
                            "receipt_id": receipt["receipt_id"],
                            "state": receipt["state"],
                            "fatal": receipt["fatal"],
                            "warnings": receipt["warnings"],
                            "facts": receipt["facts"]["counts"],
                            "checks": [{"code": c["code"], "ok": c["ok"],
                                        "detail": c["detail"]}
                                       for c in receipt["checks"] if not c["ok"]]}
        commands.append({"step": "导入回传 %s" % tid, "command":
                         "aa04 import --file demo/returns/%s" %
                         Path(returns[tid]["path"]).name})

    post = checks.run(batch, packs, receipts, reuse_facade)
    commands.append({"step": "回传后全批检查", "command":
                     "aa04 check --manifest demo/manifest_batch1.json"})
    suggestion = suggest.run(batch, packs, receipts, reuse_facade)
    commands.append({"step": "下一批并行建议", "command":
                     "aa04 suggest --manifest demo/manifest_batch1.json"})
    index = store.rebuild_index(root, batch["batch_id"])

    # ---------------- negative cases (not appended to the real receipt log) -------
    negatives = {}

    conflict_batch = manifest.load(demo_root / "manifest_batch1_conflict.json",
                                   release_root=reuse_facade.map["release_root"],
                                   project_root=str(reuse.PROJECT_ROOT))
    conflict_check = checks.ownership_conflicts(conflict_batch, reuse_facade)
    negatives["ownership_conflict"] = {
        "manifest": "demo/manifest_batch1_conflict.json",
        "detected": conflict_check["errors"],
        "conflicts": conflict_check["conflicts"],
        "overlap_risks": conflict_check["overlap_risks"],
        "note": "在实际派发前就被拦下；本演练没有创建任何工作区。",
    }

    bad_own = json.loads(json.dumps(c03_payload))
    bad_own["artifacts"].append({
        "path": "release:agenthub_context/packer.py",
        "sha256": util.sha256_file(Path(reuse_facade.map["release_root"]) /
                                   "agenthub_context" / "packer.py")})
    bad_own_path = _write_json(root / "demo" / "returns" / "AA04-C03_bad_ownership.json", bad_own)
    bad_own_receipt = results.import_result(bad_own_path, packs["AA04-C03"], batch,
                                            delivery_root=str(delivery_root))
    negatives["ownership_violation"] = {
        "file": "demo/returns/AA04-C03_bad_ownership.json",
        "state": bad_own_receipt["state"],
        "fatal": bad_own_receipt["fatal"]}

    bad_hash = json.loads(json.dumps(a03_payload))
    bad_hash["artifacts"][0]["sha256"] = "0" * 64
    bad_hash_path = _write_json(root / "demo" / "returns" / "AA04-A03_bad_hash.json", bad_hash)
    bad_hash_receipt = results.import_result(bad_hash_path, packs["AA04-A03"], batch,
                                             delivery_root=str(delivery_root))
    negatives["artifact_hash_mismatch"] = {
        "file": "demo/returns/AA04-A03_bad_hash.json",
        "state": bad_hash_receipt["state"],
        "fatal": bad_hash_receipt["fatal"]}

    # ---------------- taskbook ----------------
    taskbook = _render_taskbook(batch, packs, prompts, pre, pre_suggestion,
                                suggestion)
    util.write_text(root / "DEMO_TASKBOOK.md", taskbook)

    # ---------------- benchmark ----------------
    manual = benchmark.manual_baseline(batch["tasks"], input_chars)
    actual = benchmark.aa04_run(commands, prompt_chars, pack_chars,
                               len(batch["tasks"]))
    bench = benchmark.build(batch, manual, actual, post, suggestion,
                            pre_checks=pre,
                            extra_detections={
                                "ownership_conflicts": conflict_check["errors"]},
                            extra={
        "pre_dispatch_summary": pre["summary"],
        "pre_suggestion_width": pre_suggestion["parallel_width"],
        "post_import_summary": post["summary"],
        "context_policy": "提示词只带定位摘录；原文按 path#Lx 仍需打开",
    })
    util.write_json(root / "WORKFLOW_BENCHMARK.json", bench)

    import_doc = {
        "schema": "aa04.demo-result-import/1",
        "batch_id": batch["batch_id"],
        "generated_at": util.now_iso(),
        "taskbook": "DEMO_TASKBOOK.md",
        "formats": {
            "json": "aa04.result/1（A03 / E04）",
            "markdown_fenced_json": "AA04-C03.REPORT.md（解析为 HIGH 置信）",
            "markdown_fallback": "无 JSON 块时按模式抽取，置信度 LOW（见单元测试）",
        },
        "imports": import_docs,
        "receipts": [{"task_id": r["task_id"], "receipt_id": r["receipt_id"],
                      "state": r["state"], "fatal": r["fatal"],
                      "counts": r["facts"]["counts"]} for r in receipts],
        "checks": post,
        "suggestion": suggestion,
        "negative_cases": negatives,
        "projection_index": index,
        "authority": "projection-only; no approval, no merge, no dispatch",
    }
    util.write_json(root / "DEMO_RESULT_IMPORT.json", import_doc)

    run_doc = {
        "schema": "aa04.demo-run/1",
        "batch_id": batch["batch_id"],
        "pack_checks": {tid: pack_mod.verify(packs[tid], batch)["failed"]
                        for tid in packs},
        "prompt_checks": {tid: {"chars": prompts[tid]["chars"],
                               "tokens": prompts[tid]["tokens"],
                               "within_budget": prompts[tid]["within_budget"]}
                          for tid in prompts},
        "pre_dispatch": {"summary": pre["summary"],
                         "readiness": pre["readiness"]["tasks"],
                         "suggestion": pre_suggestion},
        "post_import": {"summary": post["summary"],
                        "readiness": post["readiness"]["tasks"],
                        "suggestion": suggestion},
        "suggestion_width": suggestion["parallel_width"],
        "commands": commands,
        "negative_cases": {
            "ownership_conflict": {
                "detected": negatives["ownership_conflict"]["detected"],
                "kinds": [c["kind"] for c in negatives["ownership_conflict"]["conflicts"]],
            },
            "ownership_violation": {"state": negatives["ownership_violation"]["state"],
                                    "fatal": negatives["ownership_violation"]["fatal"]},
            "artifact_hash_mismatch": {"state": negatives["artifact_hash_mismatch"]["state"],
                                       "fatal": negatives["artifact_hash_mismatch"]["fatal"]},
        },
        "generated_at": util.now_iso(),
    }
    util.write_json(root / "evidence" / "demo_run.json", run_doc)
    util.write_text(root / "evidence" / "demo_run.log", _render_log(run_doc, bench))
    return {"run": run_doc, "benchmark": bench, "import_doc": import_doc,
            "receipts": receipts, "index": index}


def _render_log(run_doc: dict, bench: dict) -> str:
    lines = ["AA04 offline demo run", "=" * 60,
             "batch: %s" % run_doc["batch_id"], ""]
    for check in run_doc["commands"]:
        lines.append("%-46s %s" % (check["step"], check["command"]))
    lines += ["", "pre-dispatch summary: %s" % json.dumps(
        run_doc["pre_dispatch"]["summary"], ensure_ascii=False, sort_keys=True)]
    lines += ["post-import summary: %s" % json.dumps(
        run_doc["post_import"]["summary"], ensure_ascii=False, sort_keys=True)]
    for tid, row in run_doc["negative_cases"].items():
        lines.append("negative %-22s %s" % (
            tid, json.dumps(row, ensure_ascii=False, sort_keys=True)))
    lines += ["", "manual steps: %d" % bench["manual_baseline"]["steps"],
              "aa04 steps: %d" % bench["aa04"]["steps"],
              "saved: %d (%.1f%%)" % (bench["saved"]["steps_saved"],
                                      bench["saved"]["steps_saved_pct"]),
              "chars: %d -> %d (%.1f%% reduction)"
              % (bench["saved"]["chars"]["manual_input"],
                 bench["saved"]["chars"]["aa04_prompt"],
                 bench["saved"]["chars"]["reduction_pct"]),
              "model calls: 0 | network calls: 0 | tokens: UNKNOWN", ""]
    return "\n".join(lines)


def _render_taskbook(batch: dict, packs: dict, prompts: dict,
                     pre: dict, pre_suggestion: dict, suggestion: dict) -> str:
    lines = ["# DEMO TASKBOOK — 三个独立任务的完整提示词", "",
             "批次：`%s` · %s" % (batch["batch_id"], batch["name"]), "",
             "> 用法：每个任务从对应 `## TASK` 开始，复制到**新对话**；不要把三份粘在一起。",
             "> 三份提示词都是自包含的，不需要旧对话。", "",
             "| 任务 | 标题 | 优先级 | 基线 | 提示词字符 | 依赖 |",
             "| --- | --- | --- | --- | --- | --- |"]
    for task in batch["tasks"]:
        tid = task["task_id"]
        lines.append("| `%s` | %s | %s | `%s` | %d | %s |" % (
            tid, task["title"], task["priority"],
            packs[tid]["baseline"]["digest"][:16], prompts[tid]["chars"],
            ", ".join(task["depends_on"]) or "—"))
    lines += ["", "派发前状态：", ""]
    for row in pre["readiness"]["tasks"]:
        lines.append("- `%s` → **%s**：%s" % (row["task_id"], row["level"],
                                            "; ".join(row["reasons"]) or "可开工"))
    lines += ["", "派发前可并行建议：%s" % (
        ", ".join("`%s`" % r["task_id"] for r in pre_suggestion["suggested_batch"]) or "无"),
        "", "回传后可并行建议：%s" % (
        ", ".join("`%s`（%s）" % (r["task_id"], r["mode"])
                  for r in suggestion["suggested_batch"]) or "无"),
        "", "---", ""]
    for task in batch["tasks"]:
        tid = task["task_id"]
        lines += ["", "## TASK %s · %s" % (tid, task["title"]), "",
                  "<!-- 从下一行开始复制到新对话 -->", "", prompts[tid]["text"]]
    lines.append("")
    return "\n".join(lines)
