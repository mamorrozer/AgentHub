"""E03 unified quality gate: artifact hash, compile, functional tests, independent proof,
and mutation effectiveness. Local only; never calls a model.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WEAK_PATTERNS = ("assertTrue(True)", "assert True", "pass  #", "TODO: assert", "assertEqual(1, 1)")
SKIP_PATTERNS = ("@unittest.skip", "@pytest.mark.skip", "pytest.skip(", "self.skipTest(")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _run(argv, cwd, timeout):
    started = time.time()
    try:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True,
                              timeout=timeout, encoding="utf-8", errors="replace")
        return {"rc": proc.returncode, "stdout": proc.stdout[-4000:], "stderr": proc.stderr[-4000:],
                "seconds": round(time.time() - started, 3), "timeout": False}
    except subprocess.TimeoutExpired as exc:
        return {"rc": 124, "stdout": (exc.stdout or "")[-2000:] if isinstance(exc.stdout, str) else "",
                "stderr": "TIMEOUT", "seconds": round(time.time() - started, 3), "timeout": True}
    except FileNotFoundError as exc:
        return {"rc": 127, "stdout": "", "stderr": "TOOL_MISSING:%s" % exc, "seconds": 0,
                "timeout": False}


def scan_tests(root: Path) -> dict:
    files, weak, skips = [], [], []
    for path in root.rglob("test_*.py"):
        if any(part in (".venv", "__pycache__", ".agenthub_personal") for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(root).as_posix()
        files.append(rel)
        for pattern in WEAK_PATTERNS:
            if pattern in text:
                weak.append({"file": rel, "pattern": pattern})
        for pattern in SKIP_PATTERNS:
            if pattern in text:
                skips.append({"file": rel, "pattern": pattern})
    return {"files": files, "weak": weak, "skips": skips}


def _check_artifacts(root: Path, artifacts) -> list[dict]:
    results = []
    if isinstance(artifacts, dict):
        items = list(artifacts.items())
    else:
        items = [(str(x), None) for x in (artifacts or [])]
    for rel, expected in items:
        path = (root / rel).resolve()
        try:
            inside = path.is_relative_to(root.resolve())
        except AttributeError:  # pragma: no cover - py3.8 fallback
            inside = str(path).startswith(str(root.resolve()))
        if not inside:
            results.append({"path": rel, "status": "REJECTED", "reason": "PATH_ESCAPE"})
            continue
        if not path.is_file():
            results.append({"path": rel, "status": "MISSING", "reason": "ARTIFACT_MISSING"})
            continue
        actual = sha256(path)
        if expected and str(expected).lower() != actual:
            results.append({"path": rel, "status": "HASH_MISMATCH", "expected": expected, "actual": actual})
        else:
            results.append({"path": rel, "status": "OK", "sha256": actual})
    return results


def _mutation_wrap(root: Path, mutations) -> dict:
    """把变异写入临时副本，跑测试；测试仍然全绿说明测试无效（未被杀死）。"""
    killed, survived, errors = [], [], []
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "mut"
        _copy_tree(root, work)
        for item in mutations or []:
            rel = item.get("file")
            old = item.get("old")
            new = item.get("new")
            path = work / str(rel)
            if not path.is_file():
                errors.append({"file": rel, "reason": "MUTATION_FILE_MISSING"})
                continue
            text = path.read_text(encoding="utf-8")
            if old not in text:
                errors.append({"file": rel, "reason": "MUTATION_ANCHOR_MISSING"})
                continue
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
            result = _run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
                          work, item.get("timeout", 60))
            entry = {"file": rel, "mutation": "%s -> %s" % (old, new), "rc": result["rc"]}
            if result["rc"] == 0:
                survived.append(entry)
            else:
                killed.append(entry)
        return {"killed": killed, "survived": survived, "errors": errors}


def _copy_tree(src: Path, dst: Path) -> None:
    import shutil
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".venv", "__pycache__", ".git",
                                                            ".agenthub_personal", "runs"))


def evaluate(root, spec) -> dict:
    root = Path(root).resolve()
    spec = dict(spec or {})
    gate = {"schema": "agenthub.quality-gate/1", "root": str(root), "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "checks": {}, "score": {"earned": 0, "max": 100}, "status": "FAIL", "reasons": []}
    artifacts = _check_artifacts(root, spec.get("artifacts") or {})
    gate["checks"]["artifacts"] = artifacts

    compile_files = spec.get("compile") or []
    comp = []
    for rel in compile_files:
        res = _run([sys.executable, "-B", "-m", "py_compile", rel], root, 30)
        comp.append({"file": rel, "rc": res["rc"], "status": "OK" if res["rc"] == 0 else "COMPILE_FAILED",
                     "stderr": res["stderr"][-500:]})
    gate["checks"]["compile"] = comp

    tests = scan_tests(root)
    gate["checks"]["test_inventory"] = tests
    baseline = spec.get("baseline_tests") or []
    deleted = sorted(set(baseline) - set(tests["files"]))
    gate["checks"]["deleted_tests"] = deleted

    cmd = spec.get("test_command") or [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"]
    run = _run(cmd, root, int(spec.get("test_timeout", 120)))
    gate["checks"]["tests"] = {"command": cmd, **run,
                              "status": "PASS" if run["rc"] == 0 and not run["timeout"] else
                              ("TIMEOUT" if run["timeout"] else "FAIL")}

    indep = []
    for item in spec.get("independent_commands") or []:
        if isinstance(item, dict):
            argv, timeout = item.get("argv") or [], int(item.get("timeout", 30))
        else:
            argv, timeout = item, 30
        res = _run(argv, root, timeout)
        indep.append({"argv": argv, "rc": res["rc"], "stdout": res["stdout"][-1000:],
                      "status": "OK" if res["rc"] == 0 else "FAILED"})
    gate["checks"]["independent"] = indep

    mutations = _mutation_wrap(root, spec.get("mutations") or [])
    gate["checks"]["mutation"] = mutations

    score = 0
    if artifacts and all(x["status"] == "OK" for x in artifacts):
        score += 25
    else:
        gate["reasons"].append("ARTIFACT_HASH")
    if comp and all(x["status"] == "OK" for x in comp):
        score += 10
    elif comp:
        gate["reasons"].append("COMPILE")
    tests_ok = gate["checks"]["tests"]["status"] == "PASS"
    no_skip = not tests["skips"]
    no_weak = not tests["weak"]
    if tests_ok and no_skip and no_weak:
        score += 25
    else:
        for reason, cond in (("TESTS_FAILED", not tests_ok), ("SKIPPED_TESTS", not no_skip),
                             ("WEAK_ASSERTIONS", not no_weak)):
            if cond:
                gate["reasons"].append(reason)
    if deleted:
        gate["reasons"].append("DELETED_TESTS")
    if indep and all(x["status"] == "OK" for x in indep):
        score += 15
    elif indep:
        gate["reasons"].append("INDEPENDENT_CHECK_FAILED")
    mut_total = len(mutations.get("survived", [])) + len(mutations.get("killed", []))
    if mut_total and not mutations["survived"] and not mutations["errors"]:
        score += 25
    elif mut_total and mutations["survived"]:
        gate["reasons"].append("MUTATION_SURVIVED")
    elif not mut_total:
        gate["reasons"].append("NO_MUTATION_PROOF")
    review = (spec.get("review") or {}).get("conclusion")
    if review == "ACCEPTED":
        score += 0  # 审查是必要条件，不额外给分；未通过直接判 FAIL
    elif spec.get("require_review"):
        gate["reasons"].append("REVIEW_MISSING")
    gate["score"]["earned"] = score
    blocking = {"ARTIFACT_HASH", "COMPILE", "TESTS_FAILED", "SKIPPED_TESTS", "WEAK_ASSERTIONS",
                "DELETED_TESTS", "INDEPENDENT_CHECK_FAILED", "MUTATION_SURVIVED", "REVIEW_MISSING"}
    gate["status"] = "PASS" if score >= int(spec.get("min_score", 75)) and not (set(gate["reasons"]) & blocking) else "FAIL"
    if gate["reasons"] and gate["reasons"][0] in ("TOOL_MISSING",):
        gate["status"] = "BLOCKED"
    gate["rule"] = "hash 只证明字节一致；行为正确必须由独立断言/变异击杀证明；skip、删测试、自证断言不算通过"
    return gate


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="AgentHub E03 quality gate (local only)")
    p.add_argument("root")
    p.add_argument("--spec", default="")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8")) if args.spec else {}
    result = evaluate(args.root, spec)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("STATUS", result["status"], "SCORE", result["score"]["earned"], "/100")
        print("reasons:", ", ".join(result["reasons"]) or "-")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
