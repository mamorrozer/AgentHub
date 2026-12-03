# -*- coding: utf-8 -*-
"""Coverage matrix, defect statistics, report and evidence bundle."""
from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import spec as specmod
from . import util


def coverage(summary: Dict[str, Any], cases: List[Dict[str, Any]]) -> Dict[str, Any]:
    spec = specmod.load_protocol()
    results = {r["case_id"]: r for r in summary.get("results") or []}
    rows: List[Dict[str, Any]] = []
    for req in specmod.requirements(spec):
        designed = [c for c in cases if req["id"] in (c.get("requirement_ids") or [])]
        executed = [results[c["case_id"]] for c in designed if c["case_id"] in results]
        fails = [r for r in executed if r.get("status") == "FAIL"]
        passes = [r for r in executed if r.get("status") == "PASS"]
        blocked = [r for r in executed if r.get("status") == "BLOCKED"]
        if fails:
            status = "FAIL"
        elif executed and len(passes) == len(executed):
            status = "PASS"
        elif executed and len(blocked) == len(executed):
            status = "BLOCKED"
        elif executed:
            status = "PARTIAL"
        else:
            status = "NOT_EXECUTED"
        rows.append({
            "requirement_id": req["id"], "title": req["title"],
            "designed": len(designed), "executed": len(executed),
            "passed": len(passes), "failed": len(fails), "blocked": len(blocked),
            "status": status,
            "case_ids": [c["case_id"] for c in designed],
            "failed_case_ids": [r["case_id"] for r in fails],
        })
    designed_count = len([r for r in rows if r["designed"]])
    verified_count = len([r for r in rows if r["status"] == "PASS"])
    doc = {
        "schema": "agenthub.testing.coverage/1",
        "run_id": summary.get("run_id"), "target": summary.get("target"),
        "requirement_count": len(rows),
        "design_covered": designed_count,
        "verified_pass": verified_count,
        "design_coverage_rate": round(designed_count / float(len(rows)), 4) if rows else 0,
        "verified_coverage_rate": round(verified_count / float(len(rows)), 4) if rows else 0,
        "rows": rows,
        "note": "设计覆盖表示有对应用例；验证覆盖表示该需求的所有已执行用例通过。",
    }
    return doc


def evidence_index(run_dir: Path, root: Path) -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = []
    for path in sorted(run_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.name in ("evidence_index.json", "evidence_bundle.zip"):
            continue
        rel = util.rel(run_dir, path)
        if rel.startswith("cases/"):
            kind = "case-transcript"
        elif rel.startswith("raw/"):
            kind = "raw-io"
        elif rel.startswith("repro/"):
            kind = "minimal-repro"
        elif rel.startswith("tools/") or path.suffix == ".log":
            kind = "tool-log"
        elif path.name == "plan.json":
            kind = "plan"
        elif path.name == "summary.json":
            kind = "run-summary"
        elif path.name == "REPORT.md":
            kind = "report"
        else:
            kind = "artifact"
        entries.append({"path": rel, "bytes": path.stat().st_size,
                        "sha256": util.sha256_file(path), "kind": kind})
    doc = {
        "schema": "agenthub.testing.evidence-index/1",
        "run_id": run_dir.name, "root": util.rel(root, run_dir),
        "count": len(entries), "entries": entries,
    }
    util.write_json(run_dir / "evidence_index.json", doc)
    return doc


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return ("%.6g" % value)
    return str(value)


def build_markdown(summary: Dict[str, Any], cov: Dict[str, Any],
                   defects_doc: Dict[str, Any], evidence: Dict[str, Any]) -> str:
    tri = summary.get("tri_state") or {}
    counts = summary.get("counts") or {}
    lines = [
        "# SNAP-1 合成靶标测试报告",
        "",
        "> 被测对象是本项目自行编写的合成程序，不是真实赛事题目、真实设备或独立盲测靶标。",
        "",
        "## 1. 结论",
        "",
        "| 维度 | 结果 | 说明 |",
        "| --- | --- | --- |",
        "| 测试任务 | **%s** | 计划用例 %s 个，已形成终态 %s 个；执行器错误 %s 个 |" % (
            tri.get("task_status"), (tri.get("task_detail") or {}).get("planned_cases"),
            (tri.get("task_detail") or {}).get("accounted_cases"),
            (tri.get("task_detail") or {}).get("executor_errors")),
        "| 被测程序 | **%s** | 通过 %s，失败 %s，阻断 %s |" % (
            tri.get("dut_status"), counts.get("pass"), counts.get("fail"),
            counts.get("blocked")),
        "| 缺陷发现 | **%s** | 确认 %s，待定 %s |" % (
            tri.get("defect_discovery"),
            (tri.get("defect_detail") or {}).get("confirmed"),
            (tri.get("defect_detail") or {}).get("tentative")),
        "",
        "三者独立：测试任务成功不等于被测程序通过；被测程序失败也不等于测试任务失败。",
        "",
        "## 2. 执行概况",
        "",
        "- 运行 ID：`%s`" % summary.get("run_id"),
        "- 靶标：`%s`（%s）" % (summary.get("target"), summary.get("label")),
        "- 时间：%s → %s（%s ms）" % (summary.get("started_at"), summary.get("finished_at"),
                                      summary.get("duration_ms")),
        "- 用例：总计 %s，PASS %s，FAIL %s，BLOCKED %s，ERROR %s" % (
            counts.get("total"), counts.get("pass"), counts.get("fail"),
            counts.get("blocked"), counts.get("error")),
        "- 策略：仅回环网络、无硬件、无在线模型调用、无 shell",
        "",
        "### 传输通道",
        "",
        "| 通道 | 总数 | 通过 | 失败 | 阻断 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, row in sorted((summary.get("by_channel") or {}).items()):
        lines.append("| %s | %s | %s | %s | %s |" % (
            name, row.get("total"), row.get("pass"), row.get("fail"), row.get("blocked")))
    lines += [
        "",
        "### 用例分类",
        "",
        "| 分类 | 总数 | 通过 | 失败 | 阻断 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, row in sorted((summary.get("by_category") or {}).items()):
        lines.append("| %s | %s | %s | %s | %s |" % (
            name, row.get("total"), row.get("pass"), row.get("fail"), row.get("blocked")))
    lines += [
        "",
        "## 3. 需求覆盖矩阵",
        "",
        "| 需求 | 标题 | 设计 | 执行 | 通过 | 失败 | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in cov.get("rows") or []:
        lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            row["requirement_id"], row["title"], row["designed"], row["executed"],
            row["passed"], row["failed"], row["status"]))
    lines += [
        "",
        "设计覆盖率 %.1f%%（%d/%d），验证通过率 %.1f%%（%d/%d）。" % (
            (cov.get("design_coverage_rate") or 0) * 100, cov.get("design_covered") or 0,
            cov.get("requirement_count") or 0,
            (cov.get("verified_coverage_rate") or 0) * 100, cov.get("verified_pass") or 0,
            cov.get("requirement_count") or 0),
        "",
        "## 4. 缺陷",
        "",
    ]
    defects = defects_doc.get("defects") or []
    if defects:
        lines += ["| ID | 区域 | 严重度 | 状态 | 标题 | 复现 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for defect in defects:
            repro = defect.get("minimal_repro") or {}
            lines.append("| %s | %s | %s | %s | %s | %s 步，%s/3 |" % (
                defect["defect_id"], defect.get("area"), defect.get("severity"),
                defect.get("status"), defect.get("title"),
                repro.get("step_count", "-"),
                (defect.get("reproducibility") or {}).get("reproduced", 0)))
        lines += ["", "### 缺陷详情", ""]
        for defect in defects:
            first = defect.get("first_observed") or {}
            failure = first.get("failure") or {}
            lines += [
                "#### %s · %s" % (defect["defect_id"], defect["title"]),
                "",
                "- 严重度：%s；状态：%s；区域：`%s`" % (
                    defect.get("severity"), defect.get("status"), defect.get("area")),
                "- 关联用例：%s" % ", ".join(defect.get("case_ids") or []),
                "- 期望：%s" % _fmt(failure.get("expected")),
                "- 实际：%s" % _fmt(failure.get("observed")),
                "- 根因假设（置信度 %.2f）：%s" % (
                    (defect.get("root_cause") or {}).get("confidence", 0),
                    (defect.get("root_cause") or {}).get("hypothesis")),
                "- 下一步：%s" % (defect.get("root_cause") or {}).get("next_action"),
                "- 最小复现：%s 步，稳定复现 %s/3" % (
                    (defect.get("minimal_repro") or {}).get("step_count", "-"),
                    (defect.get("reproducibility") or {}).get("reproduced", 0)),
                "",
            ]
    else:
        lines += ["本轮未记录缺陷。未发现缺陷不等于被测程序一定正确，可能由覆盖不足导致。", ""]
    lines += [
        "## 5. 证据",
        "",
        "- 计划：`%s`" % summary.get("plan"),
        "- 证据索引：`evidence_index.json`（%s 个文件）" % evidence.get("count"),
        "- 证据包：`evidence_bundle.zip`",
        "- 每份用例记录含原始请求/响应十六进制、解码帧、超时与失败原因。",
        "",
        "## 6. 限制与阻断",
        "",
    ]
    for item in summary.get("limitations") or []:
        lines.append("- %s" % item)
    for result in summary.get("results") or []:
        if result.get("status") == "BLOCKED":
            lines.append("- `%s` BLOCKED：%s" % (result.get("case_id"),
                                                result.get("blocked_reason")))
    lines += [
        "",
        "## 7. 复现",
        "",
        "```powershell",
        "python -m agenthub_testing.cli run --target %s --label %s" % (
            summary.get("target"), summary.get("label")),
        "python -m agenthub_testing.cli report --run %s" % summary.get("run_id"),
        "```",
        "",
    ]
    return "\n".join(lines)


def generate(run_id: str, root: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(root or Path(__file__).resolve().parents[1])
    run_dir = util.runs_dir(root) / run_id
    summary = util.read_json(run_dir / "summary.json")
    if not summary:
        raise FileNotFoundError("运行不存在: %s" % run_id)
    plan = util.read_json(run_dir / "plan.json") or {}
    defects_doc = util.read_json(run_dir / "defects.json") or {"defects": []}
    cov = coverage(summary, plan.get("cases") or [])
    util.write_json(run_dir / "coverage.json", cov)
    evidence = evidence_index(run_dir, root)
    report = build_markdown(summary, cov, defects_doc, evidence)
    util.write_text(run_dir / "REPORT.md", report)
    # index is re-generated so REPORT.md is included
    evidence = evidence_index(run_dir, root)
    util.write_json(run_dir / "report_manifest.json", {
        "schema": "agenthub.testing.report-manifest/1",
        "run_id": run_id, "report": "REPORT.md",
        "report_sha256": util.sha256_file(run_dir / "REPORT.md"),
        "coverage": "coverage.json", "defects": "defects.json",
        "evidence_count": evidence["count"],
    })
    return {"run_id": run_id, "report": util.rel(root, run_dir / "REPORT.md"),
            "coverage": util.rel(root, run_dir / "coverage.json"),
            "evidence": evidence["count"]}


def export_bundle(run_id: str, root: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(root or Path(__file__).resolve().parents[1])
    run_dir = util.runs_dir(root) / run_id
    if not (run_dir / "REPORT.md").is_file():
        generate(run_id, root)
    bundle = run_dir / "evidence_bundle.zip"
    manifest = []
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(run_dir.rglob("*")):
            if not path.is_file() or path.name == "evidence_bundle.zip":
                continue
            rel = path.relative_to(run_dir).as_posix()
            zf.write(path, rel)
            manifest.append({"path": rel, "sha256": util.sha256_file(path),
                             "bytes": path.stat().st_size})
        zf.writestr("BUNDLE_MANIFEST.json",
                    util_json({"run_id": run_id, "files": manifest}))
    return {"bundle": util.rel(root, bundle), "sha256": util.sha256_file(bundle),
            "files": len(manifest), "bytes": bundle.stat().st_size}


def util_json(obj: Any) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def aggregate(run_ids: List[str], root: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(root or Path(__file__).resolve().parents[1])
    rows = []
    for run_id in run_ids:
        summary = util.read_json(util.runs_dir(root) / run_id / "summary.json")
        if not summary:
            continue
        tri = summary.get("tri_state") or {}
        rows.append({
            "run_id": run_id, "target": summary.get("target"),
            "label": summary.get("label"), "counts": summary.get("counts"),
            "task_status": tri.get("task_status"), "dut_status": tri.get("dut_status"),
            "defect_discovery": tri.get("defect_discovery"),
            "defect_count": summary.get("defect_count", 0),
        })
    doc = {"schema": "agenthub.testing.aggregate/1", "run_count": len(rows),
           "rows": rows}
    util.write_json(util.runs_dir(root) / "aggregate.json", doc)
    return doc
