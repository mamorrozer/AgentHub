"""Opt-in offline restart acceptance. Use a new external scratch directory."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from zipfile import ZipFile
from io import BytesIO


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--seconds", type=int, default=7200)
    args = parser.parse_args()
    if not __debug__ or sys.version_info[:3] != (3, 12, 10) or not 2 <= args.seconds <= 10800:
        parser.error("use Windows CPython 3.12.10 with assertions and 2..10800 seconds")
    from tests.e05_harness import ROOT, migrate_root
    from n02 import config, store
    from agenthub_orchestration.async_jobs import AsyncJobService

    home = args.root.resolve()
    if home.is_relative_to(ROOT):
        parser.error("choose a fresh directory outside the application")
    home.mkdir()
    for key in list(os.environ):
        if key.upper().startswith(("AGENTHUB", "OPENAI", "DEEPSEEK", "ANTHROPIC",
                                   "GEMINI", "ARK_", "HUNYUAN", "WORKBUDDY", "CODEX")):
            os.environ.pop(key)
    os.environ.update(AGENTHUB_DATA_ROOT_MODE="test", AGENTHUB_TEST_DATA_ROOT=str(home),
                      AGENTHUB_ASYNC_EXECUTION="synthetic", AGENTHUB_JOB_MODE="queued",
                      AGENTHUB_JOB_CALLER="leader-first", AGENTHUB_JOB_ROLE="LEADER",
                      AGENTHUB_JOB_SESSION="first", PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT/"src")]),
                      PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    migrate_root(home)
    project = home / "project"
    files = project / "files"
    files.mkdir(parents=True)
    (project/"project.json").write_text(json.dumps(dict(schema="agenthub.n02.project/1", project_id="soak")))
    (files/"price.py").write_bytes(b"def price(q, rate):\n    return q + rate - 2\n")
    (files/"test_price.py").write_bytes(
        b"from price import price\nassert price(1,1)==3\nassert price(2,3)==8\n"
        b"assert price(4,0)==2\nassert price(3,5)==17\n")
    path = home / "config.json"
    path.write_text(json.dumps(dict(schema=config.SCHEMA, python=sys.executable,
                                    projects=dict(soak=dict(root=str(project),
                                                            synthetic_deadline_seconds=14400)))))
    os.environ.update(AGENTHUB_N02_CONFIG=str(path), AGENTHUB_JOB_DATA_ROOT=str(home))
    cfg = config.load(path, host_root=str(home))
    plans = home / "var/async_jobs/plans.sqlite3"
    flags = ["async-once", "--root", str(home), "--plans", str(plans),
             "--n02-config", str(path), "--lease", "1"]
    crash = """
import os,sys
sys.path.insert(0,'src/engine')
import execution_supervisor as host
finish=host.finish_step
def halt(*a,**kw):
    finish(*a,**kw)
    os._exit(75)
host.finish_step=halt
host.main()
"""
    with closing(store.open_store(cfg.ledger)) as db:
        service = AsyncJobService(cfg, db, "leader-first", session_id="first")
        key = service.submit(dict(project_id="soak", goal="修复计价测试失败"))["job_id"]
        proc = subprocess.run([sys.executable, "-B", "-c", crash, *flags], cwd=ROOT,
                              timeout=45, capture_output=True, text=True)
        assert proc.returncode == 75, proc.stderr
        service.disconnect(key, session_id="first")
        before = service.status(key)
        assert [u["state"] for u in before["units"]] == ["COMPLETED", "QUEUED", "QUEUED"]
        evidence = dict(key=key, attempt=before["units"][0]["attempt_id"],
                        run=before["units"][0]["run_id"], deadline=before["deadline_epoch"],
                        stopped_at=time.time(), exit=proc.returncode, delay=args.seconds)
        (home/"interrupted.json").write_text(json.dumps(evidence))
        print(json.dumps(evidence), flush=True)
    # No DB handles or supervisor stay alive. The timer only starts fresh clients.
    started = time.monotonic()
    time.sleep(args.seconds)
    elapsed = time.monotonic()-started
    assert elapsed >= args.seconds
    os.environ.update(AGENTHUB_JOB_CALLER="leader-second", AGENTHUB_JOB_SESSION="second")
    subprocess.run([sys.executable, "-B", "-m", "engine.execution_supervisor", *flags],
                   cwd=ROOT, timeout=90, check=True)
    bundle = home / "result.zip"
    subprocess.run([sys.executable, "-B", "-m", "agenthub_orchestration.goal",
                    "--project", "soak", "--resume", key, "--wait", "5", "--out", bundle],
                   cwd=ROOT, timeout=30, capture_output=True, check=True)
    with closing(sqlite3.connect(plans)) as ledger:
        assert ledger.execute("SELECT launches_used, launches_reserved FROM plans").fetchall() == [(3, 0)]
        event, = ledger.execute("SELECT detail FROM plan_events WHERE event='ASYNC_WAVE_RESUMED'").fetchall()
        recovery = json.loads(event[0])
        assert recovery["restored"] == ["probe1"] and recovery["deadline_at"] == evidence["deadline"]
    with ZipFile(bundle) as z:
        m = json.loads(z.read("manifest.json"))
        assert m["job_id"] == key and m["state"] == "COMPLETED" and m["test_only"]
        first = m["units"][0]
        assert first["attempt_id"] == evidence["attempt"] and first["run_id"] == evidence["run"]
        report = json.loads(z.read("artifacts/certify/review.json"))
        assert report["reassigned"] == ["price.py"] and report["failed_after"] == 0
        with ZipFile(BytesIO(z.read("artifacts/certify/candidate.zip"))) as result:
            assert result.read("price.py") == b"def price(q, rate):\n    return q * rate + 2\n"
    record = dict(key=key, elapsed_seconds=elapsed, recovery=recovery,
                  completed_at=time.time(), sha256=sha256(bundle.read_bytes()).hexdigest(),
                  provider_requests=m["usage"]["provider_requests"], verified=True)
    assert record["provider_requests"] == 0
    (home/"verified.json").write_text(json.dumps(record, indent=2))
    print(json.dumps(record))


if __name__ == "__main__":
    main()
