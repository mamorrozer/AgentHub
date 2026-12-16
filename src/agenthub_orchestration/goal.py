"""Goal-only TEST_ONLY client. Uses the existing queued job service and supervisor."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from zipfile import ZipFile, ZipInfo

from . import mcp_jobs


class GoalError(RuntimeError):
    pass


def _call(operation, **arguments):
    result = mcp_jobs.call("ah_job_" + operation, arguments, prefix="ah_job_",
                           default_role="UNBOUND", allow_legacy=False)
    if not result.get("ok"):
        raise GoalError(result.get("reason_code") or result.get("status") or "JOB_REFUSED")
    return result


def _publish(path, status, collected):
    """Publish one immutable bundle after a second byte check. Never overwrite a file."""
    manifest = {key: status[key] for key in (
        "job_id", "plan_id", "project_id", "goal", "test_only", "execution_tier", "state",
        "usage", "units", "terminal_evidence")}
    manifest["schema"] = "agenthub.goal-delivery/1"
    if status.get("rework_of"):
        manifest["rework_of"] = status["rework_of"]
    manifest["artifacts"] = []
    seen = set()
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".goal-") as temp:
        stage = Path(temp) / "delivery.zip"
        with ZipFile(stage, "w") as bundle:
            for item in collected["artifacts"]:
                name = item["name"]
                if (name.casefold() in seen or "\\" in name or ":" in name
                        or any(p in ("", ".", "..") for p in name.split("/"))):
                    raise GoalError("ARTIFACT_NAME_CONFLICT")
                seen.add(name.casefold())
                data = Path(item["path"]).read_bytes()
                if len(data) != item["size"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
                    raise GoalError("ARTIFACT_CHANGED")
                bundle.writestr(ZipInfo("artifacts/" + name), data)
                manifest["artifacts"].append({k: item[k] for k in ("name", "sha256", "size")})
            bundle.writestr(ZipInfo("manifest.json"),
                            json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=2).encode())
        if not _call("verify", job_id=status["job_id"])["verified"]:
            raise GoalError("EVIDENCE_CHANGED")
        digest = hashlib.sha256(stage.read_bytes()).hexdigest()
        os.link(stage, path)
    return {"file": str(path), "sha256": digest}


def _publication_pending(view):
    # Engine writes its terminal marker before N02. Only observe this narrow
    # handoff; an uncertain *execution* needs reconciliation, never a retry.
    return (view["state"] == "UNCERTAIN" and view.get("task_state") == "RUNNING"
            and (view.get("terminal") or {}).get("status")
            in {"COMPLETED", "FAILED", "BLOCKED", "TIMEOUT", "CANCELLED"})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("goal", nargs="?")
    parser.add_argument("--resume", metavar="JOB_ID")
    parser.add_argument("--project", required=True)
    parser.add_argument("--wait", type=int, default=120, metavar="SECONDS")
    parser.add_argument("--out", type=Path, help="New ZIP in an existing directory")
    args = parser.parse_args(argv)
    if bool(args.goal) == bool(args.resume) or not 0 <= args.wait <= 3600:
        parser.error("provide a goal or --resume, and --wait between 0 and 3600")
    result = {"ok": False, "project_id": args.project}
    try:
        if (os.environ.get("AGENTHUB_DATA_ROOT_MODE") != "test"
                or os.environ.get("AGENTHUB_ASYNC_EXECUTION") != "synthetic"
                or os.environ.get("AGENTHUB_DATA_DIR")):
            raise GoalError("TEST_HOST_REQUIRED")
        if args.out and (args.out.suffix.lower() != ".zip" or args.out.exists()
                         or not args.out.parent.is_dir()):
            raise GoalError("NEW_ZIP_REQUIRED")
        view = (_call("status", job_id=args.resume) if args.resume else
                _call("submit", job={"project_id": args.project, "goal": args.goal,
                                     "execution_tier": "SYNTHETIC"}))
        if view["project_id"] != args.project or not view["test_only"]:
            raise GoalError("PROJECT_OR_TIER_MISMATCH")
        key = view["job_id"]
        result.update(job_id=key, test_only=True)
        if view.get("repository_plan"):
            result["repository_plan"] = view["repository_plan"]
        print(json.dumps({"job_id": key, "state": view["state"]}), file=sys.stderr, flush=True)
        deadline = time.monotonic() + args.wait
        while True:
            if view.get("correction_id") and not result.get("rework_of"):
                child = _call("status", job_id=view["correction_id"])
                if (child["project_id"] != args.project or not child["test_only"]
                        or child["goal"] != view["goal"] or child.get("rework_of") != key):
                    raise GoalError("CORRECTION_BINDING_MISMATCH")
                result.update(rework_of=key, job_id=child["job_id"])
                view = child
                key = child["job_id"]
            if not (view["state"] in ("QUEUED", "RUNNING") or _publication_pending(view)
                    or (view.get("correction_eligible") and not view["deadline_expired"])):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
            view = _call("status", job_id=key)
        result.update(state=view["state"], provider_requests=view["provider_requests"])
        if _publication_pending(view):
            result.update(reason_code="PUBLICATION_UNCONFIRMED", resume=key)
            return 2
        if view["state"] in ("QUEUED", "RUNNING"):
            result.update(reason_code="OBSERVATION_TIMEOUT", resume=key)
            return 2
        if view.get("correction_eligible") and not view["deadline_expired"]:
            result.update(reason_code="CORRECTION_PENDING", resume=key)
            return 2
        if view["state"] != "COMPLETED":
            if view.get("correction_refusal"):
                result["correction_refusal"] = view["correction_refusal"]
            result.update(reason_code="JOB_NOT_COMPLETE",
                          units=[{k: u[k] for k in ("unit_id", "state", "reason_code")} for u in view["units"]])
            return 1
        if not _call("verify", job_id=key)["verified"]:
            raise GoalError("VERIFICATION_FAILED")
        collected = _call("collect", job_id=key)
        if collected["verification"] != "REHASHED" or not collected["artifacts"]:
            raise GoalError("MISSING_ARTIFACTS")
        if args.out:
            result["bundle"] = _publish(args.out, view, collected)
        result.update(ok=True, artifacts=collected["artifacts"])
        return 0
    except (GoalError, OSError, ValueError) as exc:
        result["reason_code"] = str(exc) if isinstance(exc, GoalError) else type(exc).__name__
        return 1
    finally:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
