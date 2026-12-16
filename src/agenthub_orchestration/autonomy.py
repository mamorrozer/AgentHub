"""Plan against the current checkout and export an offline TEST_ONLY repair.

Run with Python -P and an explicit PYTHONPATH pointing only to AgentHub.
No project modules are imported. Persistent hosts use the regular goal client.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from n02 import config, protocol, store
from . import goal as client
from .async_jobs import AsyncJobError, AsyncJobService
from .repo_execution import compile_repair, repair_intent
from .repo_plan import plan_repository


APP = Path(__file__).resolve().parents[2]


def bootstrap(home, files):
    # This root was allocated by this process. No existing host may be migrated.
    (home / "data_root.meta.json").write_text(json.dumps(dict(
        schema="agenthub.data-root/1", product="AgentHub", data_root_id="offline-repair",
        version="0.4.1-preview", build_id="v041-offline")))
    sys.path.insert(0, str(APP / "tools/af05_migration"))
    try:
        from ahmig import upgrade
        migration = upgrade(dict(mode="apply", data_root=str(home), app_root=str(APP)))
    finally:
        sys.path.pop(0)
    if not migration.get("ok"):
        raise client.GoalError("TEST_MIGRATION_FAILED")
    project = home / "project"
    (project / "files").mkdir(parents=True)
    (project / "project.json").write_text(json.dumps(dict(
        schema="agenthub.n02.project/1", project_id="offline")))
    for name, data in files.items():
        path = project / "files" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(data)
    path = home / "config.json"
    path.write_text(json.dumps(dict(schema=config.SCHEMA, python=sys.executable,
                                    projects=dict(offline=dict(root=str(project), repository_planning=True)))))
    os.environ["AGENTHUB_N02_CONFIG"] = str(path)
    return config.load(path, host_root=str(home))


def isolated_environment(home):
    for key in list(os.environ):
        if key.upper().startswith(("AGENTHUB", "OPENAI", "DEEPSEEK", "ANTHROPIC", "GEMINI",
                                   "ARK_", "HUNYUAN", "WORKBUDDY", "CODEX")):
            os.environ.pop(key)
    os.environ.update(AGENTHUB_DATA_ROOT_MODE="test", AGENTHUB_TEST_DATA_ROOT=str(home),
                      AGENTHUB_ASYNC_EXECUTION="synthetic", AGENTHUB_JOB_MODE="queued",
                      AGENTHUB_JOB_CALLER="offline-leader", AGENTHUB_JOB_ROLE="LEADER",
                      AGENTHUB_JOB_SESSION="offline-review", AGENTHUB_JOB_DATA_ROOT=str(home),
                      PYTHONPATH=os.pathsep.join([str(APP), str(APP/"src")]),
                      PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")


def execute(repo, goal, output, report):
    if not repair_intent(goal):
        report.update(mode="PLAN_ONLY", plan=plan_repository(repo, goal, advisory=True))
        return 2
    if output.suffix.lower() != ".zip" or output.exists() or not output.parent.is_dir():
        raise client.GoalError("NEW_ZIP_REQUIRED")
    try:
        plan = compile_repair(repo, goal)
    except protocol.DraftError as exc:
        if exc.code in {"REPOSITORY_SCOPE", "REPOSITORY_PLAN_SIZE"}:
            report.update(mode="REFUSED", plan=plan_repository(repo, goal))
        raise
    analysis = json.loads(plan[0]["prompt"].rsplit(" [", 1)[0])
    report.update(mode="TEST_ONLY", plan=analysis)
    files = {}
    for name in plan[0]["inputs"]:
        meta = protocol.scope_file(repo, name)
        data = protocol.resolve_file(repo, name).read_bytes()
        if hashlib.sha256(data).hexdigest() != meta["sha256"]:
            raise client.GoalError("SOURCE_CHANGED")
        files[name] = data
    copied = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    if compile_repair(repo, goal, expected_hashes=copied) != plan:
        raise client.GoalError("SOURCE_CHANGED")
    with tempfile.TemporaryDirectory(prefix="agenthub-offline-") as tmp:
        home = Path(tmp).resolve()
        if home.is_relative_to(repo) or home.is_relative_to(APP):
            raise client.GoalError("EXTERNAL_TEMP_REQUIRED")
        isolated_environment(home)
        cfg = bootstrap(home, files)
        with closing(store.open_store(cfg.ledger)) as db:
            service = AsyncJobService(cfg, db, "offline-leader", session_id="offline-review")
            job = service.submit(dict(project_id="offline", goal=goal, execution_tier="SYNTHETIC"))
            key = job["job_id"]
            report.update(job_id=key)
            if job["repository_plan"]["pairs"] != analysis["pairs"]:
                raise client.GoalError("PLAN_CHANGED")
            run = subprocess.run([sys.executable, "-P", "-B", "-m", "engine.execution_supervisor",
                                  "async-once", "--root", home, "--plans", home/"var/async_jobs/plans.sqlite3",
                                  "--n02-config", home/"config.json"], cwd=APP, timeout=630,
                                 capture_output=True)
            if run.returncode:
                raise client.GoalError("SUPERVISOR_FAILED")
            final = service.status(key)
            report.update(state=final["state"], launches=sum(bool(u["launch_id"]) for u in final["units"]))
            if not service.verify(key)["verified"]:
                report["diagnostics"] = [dict(unit=u["unit_id"], reason=u["reason_code"],
                    detail=((u.get("orchestration") or {}).get("ext") or {}).get("repair_rejection"))
                    for u in final["units"] if u["state"] != "COMPLETED"]
                return 1
            items = service.collect(key)
            if items["verification"] != "REHASHED" or compile_repair(repo, goal) != plan:
                raise client.GoalError("SOURCE_OR_EVIDENCE_CHANGED")
            proof = json.loads(next(Path(i["path"]).read_bytes() for i in items["artifacts"]
                                    if i["name"] == "certify/review.json"))
            if proof["failed_after"] or not proof["failed_before"] or proof["plan"] != job["repository_plan"]:
                raise client.GoalError("REVIEW_INCOMPLETE")
            report.update(bundle=client._publish(output, final, items), verified=True,
                          changed=proof["changed"], reassigned=proof["reassigned"], cases=proof["cases"])
            return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("goal")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, default=Path("agenthub-repair.zip"))
    args = parser.parse_args(argv)
    report = dict(verified=False, test_only=True, provider_requests=0, launches=0)
    try:
        if not sys.flags.safe_path or sys.version_info[:3] != (3, 12, 10) or os.name != "nt":
            raise client.GoalError("WINDOWS_PYTHON31210_SAFE_PATH_REQUIRED")
        return execute(args.repo.absolute(), args.goal.strip(), args.out.absolute(), report)
    except (client.GoalError, AsyncJobError, config.ConfigError, store.StoreError,
            ValueError, OSError, subprocess.SubprocessError) as exc:
        report["reason"] = getattr(exc, "code", str(exc)[:200])
        return 1
    finally:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
