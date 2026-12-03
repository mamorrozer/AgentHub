#!/usr/bin/env python3
"""Build a concise software-testing report from the recorded artifacts."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path.cwd()
RESULTS = ROOT / "results"


def load(name, default=None):
    path = RESULTS / name
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> int:
    req = load("requirement_analysis.json", {}) or {}
    cases = load("test_cases.json", {}) or {}
    outcome = load("test_outcome.json", {}) or {}
    defects = load("defect_evidence.json", {}) or {}
    validation = load("protocol_validation.json", {}) or {}
    lines = [
        "# 软件测试报告",
        "",
        "## 结论",
        "",
        "**%s** — 实际执行 %d 个用例，通过 %d，失败 %d，缺陷 %d 个。" % (
            "FAIL" if defects.get("defect_count") else "PASS",
            outcome.get("ran", 0), outcome.get("passed", 0),
            outcome.get("failed", 0), defects.get("defect_count", 0)),
        "",
        "## 覆盖",
        "",
        "| 项 | 数量 |",
        "| --- | --- |",
        "| 需求条目 | %d |" % len(req.get("requirements") or []),
        "| 设计用例 | %d |" % len(cases.get("cases") or []),
        "| 执行用例 | %d |" % outcome.get("ran", 0),
        "| 歧义待澄清 | %d |" % len(req.get("ambiguities") or []),
        "",
        "N02 协议校验: %s" % ("通过" if validation.get("ok") else "失败"),
        "",
        "## 缺陷",
        "",
        "| ID | 测试 | 严重度 | 期望 | 实际 |",
        "| --- | --- | --- | --- | --- |",
    ]
    if defects.get("defects"):
        for defect in defects["defects"]:
            lines.append("| %s | %s | %s | %s | %s |" % (
                defect["defect_id"], defect["test"], defect["severity"],
                defect["expected"], defect["observed"]))
    else:
        lines.append("| - | - | - | 无缺陷 | 无缺陷 |")
    lines += [
        "",
        "## 证据",
        "",
        "- 执行日志: `%s` (sha256=%s)" % (outcome.get("log_path"),
                                           outcome.get("log_sha256", "")[:16]),
        "- 缺陷证据: `results/defect_evidence.json`",
        "- 用例: `results/test_cases.json`",
        "",
        "## 限制",
        "",
        "- 本报告来自冻结源码的真实 unittest 执行；没有真实模型在线调用。",
        "- 内容质量仍需人工或独立 Review，不因结构化校验通过而自动接受。",
        "",
    ]
    (RESULTS / "TEST_REPORT.md").write_text("\n".join(lines), encoding="utf-8",
                                           newline="\n")
    print(json.dumps({"report": "results/TEST_REPORT.md"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
