"""Integrate verified Worker outputs on a pinned Git snapshot."""
from __future__ import annotations

import re
import secrets
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

from .manifest import MAX_ARTIFACT_BYTES, _no_link_components, _regular_file
from .storage import atomic_write_json, sha256_file, utc_now

FIELDS = ("prompt", "expected_artifacts", "inputs", "task_kind", "risk",
          "provider", "model", "effort", "timeout")


def definition(single):
    return {
        "name": "ah_parallel_dispatch",
        "description": (
            "Run 2–4 independent tasks concurrently on clean Git HEAD. Use explicit tracked "
            "inputs and disjoint outputs. Run Python tests on the combined commit and create "
            "a local candidate branch only on success. Synchronous. Defaults to dry-run."
        ),
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "required": ["project", "tasks", "regression_command"],
            "properties": {
                "project": {"type": "string"},
                "tasks": {"type": "array", "minItems": 2, "maxItems": 4, "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["prompt", "expected_artifacts"],
                    "properties": {k: single["properties"][k] for k in FIELDS},
                }},
                "regression_command": {"type": "array", "items": {"type": "string"},
                                       "description": "python -m unittest ... or python -m pytest ..."},
                "dry_run": {"type": "boolean", "default": True},
            },
        },
    }


def git(root, *args):
    proc = subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(root), "-c", "core.hooksPath=/dev/null",
         "-c", "user.name=AgentHub", "-c", "user.email=agenthub@localhost", *args],
        capture_output=True, timeout=90, encoding="utf-8", errors="replace",
    )
    if proc.returncode:
        raise ValueError(f"GIT_{args[0].upper()}_FAILED: {proc.stderr[:400]}")
    return proc.stdout.strip()


def clean(root, base):
    if git(root, "rev-parse", "HEAD") != base or git(root, "status", "--porcelain", "-uno"):
        raise ValueError("HEAD_CHANGED_OR_TRACKED_CHANGES")


def plan(args, root, mcp):
    tasks = args.get("tasks")
    if (set(args) - {"project", "tasks", "regression_command", "dry_run"}
            or type(args.get("dry_run", True)) is not bool
            or not isinstance(tasks, list) or not 2 <= len(tasks) <= 4):
        raise ValueError("INVALID_BATCH")
    cmd = args.get("regression_command")
    if not isinstance(cmd, list) or cmd[:3] not in (
            ["python", "-m", "unittest"], ["python", "-m", "pytest"]):
        raise ValueError("TEST_COMMAND_REQUIRED")
    _, code, _ = mcp._validate_local_check_command(cmd, root, root)
    if code:
        raise ValueError(code)
    jobs, paths = [], set()
    for task in tasks:
        if (not isinstance(task, dict) or set(task) - set(FIELDS)
                or not isinstance(task.get("prompt"), str)
                or type(task.get("timeout", 180)) is not int
                or task.get("risk", "low") not in ("low", "medium", "high", "critical")):
            raise ValueError("INVALID_TASK")
        job = dict(task, project=str(root), from_git_diff=False)
        for key in ("inputs", "expected_artifacts"):
            raw = job.get(key, [])
            files = mcp._validate_relpath_list(raw, key)
            if files != raw or len(files) > 64:
                raise ValueError("INVALID_PATH_LIST")
            for rel in files:
                if any(p.casefold() == ".git" or p.endswith(".") for p in rel.split("/")):
                    raise ValueError("INVALID_PATH")
                file = _no_link_components(root / rel, root)
                if key == "inputs":
                    git(root, "ls-files", "--error-unmatch", "--", rel)
                    if not _regular_file(file):
                        raise ValueError("INPUT_NOT_FILE")
                else:
                    if file.exists():
                        git(root, "ls-files", "--error-unmatch", "--", rel)
                        if not _regular_file(file):
                            raise ValueError("OUTPUT_NOT_FILE")
                    path = rel.casefold() + "/"
                    if any(path.startswith(p) or p.startswith(path) for p in paths):
                        raise ValueError("OVERLAPPING_OUTPUTS")
                    paths.add(path)
        jobs.append(job)
    return jobs


def integrate(tree, jobs, workers, results):
    files = []
    for job, worker, result in zip(jobs, workers, results, strict=True):
        records = {a["path"]: a["sha256"] for a in result["artifacts"]}
        if set(records) != set(job["expected_artifacts"]) or result.get("model_match") is False:
            raise ValueError("UNVERIFIED_RESULT")
        for name, digest in records.items():
            src = _no_link_components(worker / name, worker)
            dst = _no_link_components(tree / name, tree)
            if not _regular_file(src) or src.stat().st_size > MAX_ARTIFACT_BYTES:
                raise ValueError("INVALID_ARTIFACT")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
            if sha256_file(dst) != digest:
                raise ValueError("ARTIFACT_HASH_MISMATCH")
            files.append(name)
    git(tree, "add", "--", *files)
    changed = git(tree, "diff", "--cached", "--name-only", "-z").rstrip("\0").split("\0")
    if not set(changed) <= set(files):
        raise ValueError("NO_CHANGES_OR_UNEXPECTED_PATH")
    git(tree, "commit", "--no-gpg-sign", "-m", "Integrate parallel AgentHub tasks")
    return git(tree, "rev-parse", "HEAD")


def run(args, mcp):
    run_id = "parallel-" + secrets.token_hex(8)
    out = dict(schema="agenthub.mcp.parallel/1", run_id=run_id, created_at=utc_now(),
               ok=False, status="BLOCKED", model_requests=0)
    try:
        if type(args.get("dry_run", True)) is not bool:
            raise ValueError("INVALID_DRY_RUN")
        root = mcp._resolve_project_dir(args.get("project"))
        trust, error = mcp.trust_policy.match_trust_root(args["project"])
        if not trust or error:
            raise ValueError(error or "TRUST_ROOT_REQUIRED")
        if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
            raise ValueError("REPOSITORY_ROOT_REQUIRED")
        base = out["base"] = git(root, "rev-parse", "HEAD")
        clean(root, base)
        jobs = plan(args, root, mcp)
        plans = out["workers"] = [
            mcp._handle_ah_dispatch_task(dict(job, dry_run=True))["structuredContent"]
            for job in jobs
        ]
        for p in plans:
            if not p["ok"] or p.get("auth_source") != "trust_root":
                raise ValueError(p.get("reason_code") or "TRUST_ROOT_REQUIRED")
            quota = p["quota_status"]
            if quota["daily_budget"]["remaining"] < len(jobs):
                raise ValueError("INSUFFICIENT_DAILY_BUDGET")
            budget = quota["launch_budget"]
            if budget.get("remaining") is not None and budget["remaining"] < sum(
                    x.get("provider") == p["provider"] for x in plans):
                raise ValueError("INSUFFICIENT_LAUNCH_BUDGET")
        for job, prepared in zip(jobs, plans, strict=True):
            job.update(provider=prepared["provider"], model=prepared["model"])
        if args.get("dry_run", True):
            return dict(out, ok=True, status="DRY_RUN")

        data = mcp._resolve_data_root_safe()
        if data is None:
            raise ValueError("DATA_ROOT_REQUIRED")
        report = data / "parallel" / (run_id + ".json")
        out.update(status="RUNNING", report=str(report))
        atomic_write_json(report, dict(out, status="UNCERTAIN", replay_allowed=False,
                                       reconcile_required=True, model_requests=None,
                                       reason_code="UNKNOWN_REQUIRES_RECONCILE"))
        parent = root / (".ah-" + run_id)
        with ExitStack() as stack:
            parent.mkdir()
            stack.callback(parent.rmdir)

            def checkout(name, ref):
                path = parent / name
                git(root, "worktree", "add", "--detach", str(path), ref)
                stack.callback(git, root, "worktree", "remove", "--force", str(path))
                return path

            workers = [checkout(str(i), base) for i in range(len(jobs))]
            clean(root, base)
            for job, worker in zip(jobs, workers):
                for name in job.get("inputs", []):
                    if sha256_file(worker / name) != sha256_file(root / name):
                        raise ValueError("INPUT_CHANGED")

            def dispatch(pair):
                job, worker = pair
                try:
                    return mcp._handle_ah_dispatch_task(job, delivery_tree=worker)["structuredContent"]
                except Exception as exc:
                    return dict(ok=False, status="UNCERTAIN", reason_code=type(exc).__name__, model_requests=None)

            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                results = out["workers"] = list(pool.map(dispatch, zip(jobs, workers)))
            counts = [r["model_requests"] for r in results]
            out["model_requests"] = None if None in counts else sum(counts)
            if any(r.get("status") == "UNCERTAIN" for r in results):
                out.update(status="UNCERTAIN", reconcile_required=True, replay_allowed=False)
                raise ValueError("UNKNOWN_REQUIRES_RECONCILE")
            if not all(r["ok"] for r in results):
                raise ValueError("WORKER_FAILED")
            commit = integrate(checkout("merge", base), jobs, workers, results)
            test = checkout("test", commit)
            check = out["regression"] = mcp._execute_local_check_core(
                str(test), args["regression_command"])
            if not check["ok"]:
                raise ValueError("REGRESSION_FAILED")
            summary = check["summary"]
            if args["regression_command"][2] == "unittest":
                count = re.search(r"Ran (\d+) tests? in ", summary)
                skipped = re.search(r"skipped=(\d+)", summary)
                if not count or int(count[1]) <= (int(skipped[1]) if skipped else 0):
                    raise ValueError("NO_EXECUTED_TESTS")
            elif not re.search(r"\b[1-9]\d* passed\b", summary):
                raise ValueError("NO_PASSING_TESTS")
            clean(test, commit)
        clean(root, base)
        branch = "agenthub/" + run_id
        git(root, "branch", branch, commit)
        out.update(status="CANDIDATE_READY", ok=True, branch=branch, commit=commit)
    except Exception as exc:
        if out["status"] != "UNCERTAIN":
            out.update(status="FAILED" if "report" in out else "BLOCKED")
        out["reason_code"] = str(exc)[:500]
    if "report" in out:
        try:
            atomic_write_json(Path(out["report"]), out)
        except OSError:
            out.update(ok=False, status="UNCERTAIN", reason_code="STATE_WRITE_FAILED",
                       reconcile_required=True, replay_allowed=False)
    return out
