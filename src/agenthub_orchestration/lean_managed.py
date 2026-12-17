"""Delegate dependent, repository-wide jobs to the installed workflow client."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from agenthub_workers.storage import atomic_write_json, path_lock, read_json


def _client_path():
    configured = os.environ.get("AGENTHUB_LEAN_CLIENT", "").strip()
    if not configured:
        return None
    client = Path(configured)
    return client if client.is_absolute() and client.is_file() else None


def call(folder, tool, args):
    client = _client_path()
    if client is None:
        return dict(ok=False, status="BLOCKED", reason_code="MANAGED_CLIENT_NOT_CONFIGURED")
    with (folder / "managed.log").open("ab") as log:
        proc = subprocess.run([sys.executable, "-B", "-E", "-X", "utf8", str(client), tool],
                              input=json.dumps(args).encode(), stdout=subprocess.PIPE, stderr=log)
    return json.loads(proc.stdout)


def workflow(folder, job=None, agy=None, rpc=call):
    with path_lock(folder / "execution"):
        result = folder / "summary.json"
        marker = folder / "managed.json"
        if result.exists():
            return read_json(result)
        try:
            if marker.exists():
                log = folder / "managed.log"
                lines = log.read_text(encoding="utf8", errors="replace").splitlines() if log.exists() else []
                run_id = next((line[7:] for line in lines if line.startswith("run_id=")), None)
                if not run_id:
                    return dict(status="UNCERTAIN", reason="no managed run identifier; no replay")
                while True:
                    info = rpc(folder, "ah_task_status", dict(run_id=run_id, include_stages=False))
                    if info.get("status") not in {"ACCEPTED","PENDING","QUEUED","RUNNING"}:
                        break
                    time.sleep(3)
            else:
                args = dict(project=str(Path(job.get("project", ".")).resolve()), prompt=job["goal"],
                            inputs=list(job.get("inputs", {})), expected_artifacts=job.get("outputs") or [],
                            provider="antigravity-cli", dep_summary_mode="summary", dry_run=True,
                            implement_model=agy or "gemini-4-hydrogen-low",
                            review_model=agy or "gemini-4-hydrogen-low")
                if job.get("leader_plan"):
                    args["prompt"] += "\nFollow this approved plan and file scope:\n" + json.dumps(
                        {key: job.get(key) for key in ("leader_plan", "tasks", "depends_on")}, ensure_ascii=False)
                if job.get("verify_cmd"):
                    args["verify_cmd"] = job["verify_cmd"]
                atomic_write_json(marker, args)
                info = rpc(folder, "ah_workflow_run", args)
                if info.get("ok") and info.get("status") not in {"BLOCKED","REJECTED","FAILED"}:
                    if not agy:
                        info = dict(status="BLOCKED", reason_code="MANAGED_MODEL_OPT_IN_REQUIRED")
                    else:
                        info = rpc(folder, "ah_workflow_run", dict(args, dry_run=False))
            atomic_write_json(folder / "managed-result.json", info)
            summary = {k:info[k] for k in ("status","run_id","reason_code","blockers","model_requests",
                                           "candidate_commit","report_path") if k in info}
            summary.setdefault("status", "UNCERTAIN")
            summary["folder"] = str(folder)
            atomic_write_json(result, summary)
            return summary
        except (OSError, ValueError, KeyError) as exc:
            return dict(status="UNCERTAIN", reason=str(exc)[:160], folder=str(folder))
