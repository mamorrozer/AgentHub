"""Bind a repository analysis to a host-owned, bounded E05 repair graph."""
from __future__ import annotations

import json
from pathlib import Path
import re

from n02 import protocol as p
from .repo_plan import plan_repository


def repair_intent(goal):
    return bool(re.search(r"(?:修复|修正|修好|解决|\b(?:fix|repair|correct|resolve)\b)", goal, re.I)
                and re.search(r"(?:测试|断言|失败|错误|缺陷|回归|边界|\b(?:tests?|fail\w*|bug\w*|regression\w*|assertions?)\b)", goal, re.I)
                and not re.search(r"[?？]|不要|禁止|如何|怎么|(?:仅|只)(?:需|给出|提供|分析|规划|计划|建议)|不(?:执行|修改|改动)|\b(?:not|don't|without|never|how|explain|plan|suggest|describe|analyze)\b", goal, re.I))


def deadline_policy(cfg, project_id, marker):
    """Only a registered host can grant a longer observation window."""
    try:
        entry = cfg.raw["projects"][project_id]
        if cfg.source_path is not None:
            live = json.loads(cfg.source_path.read_text(encoding="utf-8-sig"))
            if live["schema"] != cfg.raw["schema"] or live["projects"][project_id] != entry:
                raise ValueError
        if entry.get("repository_planning") is True:
            marker = dict(marker, repository_planning=True)
        seconds = entry.get("synthetic_deadline_seconds")
        if seconds is None:
            return marker
        if type(seconds) is not int or not 1 <= seconds <= 86400:
            raise ValueError
        return dict(marker, repo_deadline=seconds)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        raise p.DraftError("REPOSITORY_POLICY", "host registration missing or changed") from exc


def compile_repair(root: Path, goal: str, *, expected_hashes=None):
    from n02.async_protocol import MAX_UNIT_INPUTS, MAX_PROMPT, repair_fingerprint
    try:
        analysis = plan_repository(root, goal)
    except (ValueError, OSError, RecursionError) as exc:
        raise p.DraftError("REPOSITORY_SCAN", str(exc)) from exc
    pairs = analysis["repair_pairs"]
    paths = sorted({name for pair in pairs for name in pair.values()})
    sources = sorted({pair["source"] for pair in pairs})
    if (not pairs or analysis["issues"] or len(paths) > MAX_UNIT_INPUTS
            or len(paths) != len(sources) + len(pairs) or len(analysis["waves"]) != 2
            or sorted(analysis["inventory"]["hashes"]) != paths):
        raise p.DraftError("REPOSITORY_SCOPE",
                           "need independent Python modules with all test files mapped")
    for name in paths:
        if (not re.fullmatch(r"(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*\.py", name)
                or p.scope_file(root, name)["sha256"] != analysis["inventory"]["hashes"][name]):
            raise p.DraftError("REPOSITORY_INPUT", "unsupported path or changed input")
    if expected_hashes is not None and expected_hashes != analysis["inventory"]["hashes"]:
        raise p.DraftError("SOURCE_CHANGED", "copied bytes differ from planned inputs")
    probes = ["probe1", "probe2"][:len(sources)]
    spec = dict(schema="agenthub.repo-repair/1", goal=goal, complexity=analysis["complexity"],
                risk=analysis["risk"], signals=analysis["signals"], acceptance=analysis["acceptance"],
                waves=[probes, ["replan"], ["certify"]], pairs=pairs,
                assignments={name: probes[i % len(probes)] for i, name in enumerate(sources)},
                analysis_sha256=p.sha256_text(p.canonical_json(analysis)))
    prompt = p.canonical_json(spec) + " [" + repair_fingerprint(repository=True) + "]"
    if len(prompt) > MAX_PROMPT:
        raise p.DraftError("REPOSITORY_PLAN_SIZE", "plan exceeds approved prompt limit")

    def unit(name, deps, artifacts, mode):
        return dict(unit_id=name, depends_on=deps, expected_artifacts=artifacts,
                    inputs=paths, prompt=prompt, runner_mode="repair_repo_" + mode, worker="synthetic")

    return [unit(name, [], ["attempt.json"], "probe") for name in probes] + [
        unit("replan", probes, ["decision.json"], "replan"),
        unit("certify", probes + ["replan"], ["candidate.zip", "review.json", "changes.patch"], "certify")]
