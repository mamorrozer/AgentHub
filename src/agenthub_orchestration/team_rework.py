"""One explicitly budgeted correction for a settled synthetic review failure."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

from n02 import approval, epoch_gate, protocol, store


def require(ok):
    if not ok:
        raise protocol.DraftError("CORRECTION_REFUSED", "unconfirmed or changed business rejection")


def token(parent):
    return "review-fix-" + sha256(parent.encode()).hexdigest()


def child_id(db, parent):
    row = db.find_by_idempotency(token(parent))
    if row and (db.view(row).get("async") or {}).get("rework_of") == parent:
        return row["task_id"]
    return None


def rejection(units, policy):
    if not policy or [u["state"] for u in units] != ["COMPLETED"]*3 + ["FAILED"]:
        return None
    extension = (units[-1].get("orchestration") or {}).get("ext") or {}
    mismatch = extension.get("review_failure") or {}
    name = mismatch.get("check")
    if (name in policy["owners"] and mismatch.get("expected_sha256")
            and mismatch.get("actual_sha256") and mismatch["expected_sha256"] != mismatch["actual_sha256"]):
        return name
    return None


def feedback(cfg, project, goal, parent, policy):
    """Revalidate both stores, the approval and every precursor byte on each use."""
    from .async_jobs import AsyncJobService, SYNTHETIC_APPROVER
    with closing(store.TaskStore(cfg.ledger, read_only=True)) as db:
        row = db.find(parent)
        require(row is not None)
        task = db.view(row)
        spec = task["async"]
        require(task["state"] == store.FAILED and task["project_id"] == project
                and task["goal"] == goal and task["approved_by"] == SYNTHETIC_APPROVER
                and task["result_status"] == "FAILED" and spec and not spec["rework_of"]
                and not spec["parent_job_id"] and spec["execution_tier"] == "SYNTHETIC"
                and spec["max_launches"] == 4 and len(spec["units"]) == 4
                and all(u["runner_mode"] == "host_team" for u in spec["units"]))
        require(epoch_gate.check_task(task, cfg, conn=db.db).get("ok")
                and approval._check_bound_content(cfg, db, parent, task).get("ok"))
        view = AsyncJobService(cfg, db, "review-recheck").status(parent)
    terminal = view["terminal"]
    units = view["units"]
    check = rejection(units, policy)
    require(check and view["state"] == "FAILED" and view["plan_state"] == "FAILED"
            and not view["cancel_requested"] and not view["deadline_expired"]
            and terminal and terminal["status"] == "FAILED"
            and terminal["terminal_evidence"]["all_trees_empty"] is True
            and terminal["terminal_evidence"]["started_units"] == 4
            and [u["unit_id"] for u in units] == ["plan", "left", "right", "review"]
            and all(u["launch_id"] and u["attempt_id"] for u in units)
            and len({u["launch_id"] for u in units}) == 4
            and [u["exit_code"] for u in units] == [0, 0, 0, 3])
    root = Path(cfg.data_root).resolve()

    def read(rel, digest, size):
        path = root / rel
        require(path.resolve() == path and path.is_file() and path.stat().st_size == size)
        data = path.read_bytes()
        require(sha256(data).hexdigest() == digest)
        return json.loads(data)

    rel = "async_jobs/" + parent + "/job_result.json"
    require(task["result_rel_path"] == terminal["result_rel_path"] == rel
            and task["result_sha256"] == terminal["result_sha256"]
            and task["result_bytes"] == terminal["result_bytes"])
    result = read(rel, task["result_sha256"], task["result_bytes"])
    require(result["job_id"] == parent and result["plan_id"] == view["plan_id"]
            and result["state"] == "FAILED" and result["test_only"] is True
            and len(result["units"]) == 4 and result["artifacts"] == view["artifacts"])
    for recorded, live in zip(result["units"], units):
        require(recorded["status"] == live["state"]
                and all(recorded[k] == live[k] for k in ("unit_id", "run_id", "orchestration", "artifacts"))
                and live["orchestration"]["identity"]["attempt_id"] == live["attempt_id"])
    expected = ["plan/plan.json", "left/edits.json", "right/edits.json"]
    require([a["name"] for a in result["artifacts"]] == expected)
    contents = []
    for item in result["artifacts"]:
        role, name = item["name"].split("/")
        rel = f"async_jobs/{parent}/units/{role}/outputs/{name}"
        require(item["rel_path"] == rel)
        contents.append(read(rel, item["sha256"], item["size"]))
    paths = {role: sorted(scope["paths"]) for role, scope in contents[0]["assignments"].items()}
    require(paths["left"] == sorted(contents[1]) and paths["right"] == sorted(contents[2]))
    mismatch = units[-1]["orchestration"]["ext"]["review_failure"]
    pins = json.loads(spec["units"][-1]["prompt"])["expected_sha256"]
    require(pins[check] == mismatch["expected_sha256"])
    return dict(parent=parent, prior_result_sha256=task["result_sha256"], check=check,
                expected_sha256=mismatch["expected_sha256"], actual_sha256=mismatch["actual_sha256"],
                failed_owner=policy["owners"][check], paths=paths, deadline=view["deadline_epoch"])


def schedule(cfg, db):
    """The regular supervisor scans failed roots; the idempotency index owns deduplication."""
    from .async_jobs import AsyncJobError, AsyncJobService
    for project, entry in cfg.raw["projects"].items():
        team = entry.get("synthetic_team") if isinstance(entry, dict) else None
        if not isinstance(team, dict) or not team.get("review_rework"):
            continue
        rows = db.db.execute(
            "SELECT task_id FROM tasks WHERE project_id=? AND state='FAILED' "
            "AND result_status='FAILED' AND async_spec IS NOT NULL AND approval_expires_at>? "
            "AND NOT EXISTS (SELECT 1 FROM events WHERE events.task_id=tasks.task_id "
            "AND events.action='correction_refused')",
            (project, protocol.iso(protocol.now_utc()))).fetchall()
        for row in rows:
            key = row["task_id"]
            task = db.task(key)
            spec = task.get("async") or {}
            if (spec.get("rework_of") or spec.get("parent_job_id")
                    or not spec.get("units") or spec["units"][0].get("runner_mode") != "host_team"):
                continue
            existing = db.find_by_idempotency(token(key))
            if existing and existing["state"] != store.RECEIVED:
                continue
            try:
                service = AsyncJobService(cfg, db, "review-supervisor", role="SUPERVISOR")
                status = service.status(key)
                if not status.get("correction_eligible") or status["deadline_expired"]:
                    continue
                service.rework(key, dict(project_id=project, goal=task["goal"],
                                         execution_tier="SYNTHETIC", idempotency_key=token(key),
                                         expires_at=task["approval_expires_at"]))
            except (AsyncJobError, store.StoreError, ValueError, OSError) as exc:
                # Never fall back to an unlinked task. Preserve the decision so
                # the next sweep cannot loop indefinitely on a permanent refusal.
                if db.find_by_idempotency(token(key)) is None:
                    db.event(key, "correction_refused", actor="review-supervisor",
                             state=store.FAILED,
                             detail={"reason": getattr(exc, "code", type(exc).__name__)})
