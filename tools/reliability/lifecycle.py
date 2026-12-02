"""C01 crash-consistent step lifecycle + restart reconciliation.

Independent harness (does not modify mainline core). It encodes the contract:
- RUNNING + dead pid + valid artifact -> ADOPT (no relaunch)
- RUNNING + dead pid + no artifact   -> REQUEUE (attempt preserved)
- UNCERTAIN                          -> MANUAL_REQUIRED (never auto replay)
- orphan reservation                 -> released exactly once
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

LEDGER_DIR = ".agenthub_personal"
LEDGER_NAME = "recovery/ledger.json"


def ledger_path(project) -> Path:
    return Path(project).resolve() / LEDGER_DIR / LEDGER_NAME


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class Ledger:
    def __init__(self, project):
        self.project = Path(project).resolve()
        self.path = ledger_path(self.project)
        if not self.path.is_file():
            _write(self.path, {"schema": "agenthub.recovery.ledger/1", "budget": {"max": 8, "reserved": 0, "used": 0},
                               "steps": [], "events": []})
        self.doc = json.loads(self.path.read_text(encoding="utf-8-sig"))

    def save(self):
        _write(self.path, self.doc)

    def event(self, kind, **data):
        self.doc["events"].append({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, **data})

    def step(self, step_id):
        for s in self.doc["steps"]:
            if s["step_id"] == step_id:
                return s
        raise KeyError(step_id)

    def add_step(self, step_id, agent="local"):
        self.doc["steps"].append({"step_id": step_id, "agent": agent, "status": "QUEUED", "attempt": 0,
                                  "pid": 0, "launch_token": "", "artifact": "", "sha256": "",
                                  "reason": "", "updated": time.strftime("%Y-%m-%dT%H:%M:%S")})
        self.save()

    def reserve(self, step_id):
        s = self.step(step_id)
        if s["status"] == "RUNNING":
            raise RuntimeError("LAUNCH_DUPLICATE_BLOCKED")
        if s["status"] == "UNCERTAIN":
            raise RuntimeError("RECONCILE_REQUIRED_BEFORE_RESUME")
        if s["status"] == "COMPLETED":
            raise RuntimeError("STEP_ALREADY_COMPLETED")
        b = self.doc["budget"]
        if b["used"] + b["reserved"] >= b["max"]:
            s["status"] = "BLOCKED"
            s["reason"] = "LAUNCH_BUDGET_EXHAUSTED"
            self.save()
            raise RuntimeError("LAUNCH_BUDGET_EXHAUSTED")
        b["reserved"] += 1
        s["status"] = "RUNNING"
        s["attempt"] += 1
        s["launch_token"] = "%s-%d-%d" % (step_id, s["attempt"], int(time.time() * 1000))
        self.event("RESERVE", step=step_id, attempt=s["attempt"])
        self.save()

    def bind_process(self, step_id, pid):
        s = self.step(step_id)
        s["pid"] = int(pid)
        self.event("LAUNCH", step=step_id, pid=pid)
        self.save()

    def write_artifact(self, step_id, rel, content):
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        s = self.step(step_id)
        s["artifact"] = rel
        s["sha256"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
        self.event("ARTIFACT", step=step_id, path=rel, sha256=s["sha256"])
        self.save()

    def complete(self, step_id):
        s = self.step(step_id)
        b = self.doc["budget"]
        b["reserved"] = max(0, b["reserved"] - 1)
        b["used"] += 1
        s["status"] = "COMPLETED"
        s["pid"] = 0
        self.event("COMPLETE", step=step_id, used=b["used"])
        self.save()

    def uncertain(self, step_id, reason="CRASH_AFTER_SUBMIT"):
        s = self.step(step_id)
        s["status"] = "UNCERTAIN"
        s["reason"] = reason
        self.save()

    def fail(self, step_id, reason):
        s = self.step(step_id)
        b = self.doc["budget"]
        b["reserved"] = max(0, b["reserved"] - 1)
        b["used"] += 1
        s["status"] = "FAILED"
        s["reason"] = reason
        self.save()


def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        # 零副作用探测：tasklist 只看指定 PID
        import subprocess
        try:
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % int(pid), "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=10).stdout
            return str(pid) in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _artifact_ok(project: Path, step: dict) -> bool:
    rel = step.get("artifact")
    if not rel:
        return False
    path = project / rel
    if not path.is_file():
        return False
    if step.get("sha256"):
        return hashlib.sha256(path.read_bytes()).hexdigest() == step["sha256"]
    return True


def reconcile(project) -> dict:
    led = Ledger(project)
    project = led.project
    actions, manual, problems = [], [], []
    for step in led.doc["steps"]:
        status = step.get("status")
        if status == "RUNNING":
            alive = pid_alive(int(step.get("pid") or 0))
            if alive:
                actions.append({"step": step["step_id"], "action": "WAIT_PROCESS",
                                "reason": "进程仍存活，禁止重复启动", "pid": step["pid"]})
            elif _artifact_ok(project, step):
                step["status"] = "COMPLETED"
                step["pid"] = 0
                led.doc["budget"]["reserved"] = max(0, led.doc["budget"]["reserved"] - 1)
                led.doc["budget"]["used"] += 1
                actions.append({"step": step["step_id"], "action": "ADOPT_ARTIFACT",
                                "reason": "进程已退出但产物哈希有效，收编不重跑"})
            else:
                step["status"] = "QUEUED"
                step["pid"] = 0
                led.doc["budget"]["reserved"] = max(0, led.doc["budget"]["reserved"] - 1)
                actions.append({"step": step["step_id"], "action": "REQUEUE",
                                "reason": "无有效产物；保留 attempt，重新排队而非已成功"})
        elif status == "UNCERTAIN":
            manual.append({"step": step["step_id"], "reason": step.get("reason") or "UNCERTAIN",
                           "action": "RECONCILE_THEN_RESUME"})
        elif status == "COMPLETED":
            if step.get("artifact") and not _artifact_ok(project, step):
                problems.append({"step": step["step_id"], "problem": "COMPLETED_BUT_ARTIFACT_MISSING_OR_HASH"})
                step["status"] = "UNCERTAIN"
                step["reason"] = "COMPLETED_ARTIFACT_INVALID"
        elif status == "RUNNING":
            pass
    # 预算一致性：reserved 不得超过实际 RUNNING 数
    running = sum(1 for s in led.doc["steps"] if s.get("status") == "RUNNING")
    if led.doc["budget"]["reserved"] > running:
        actions.append({"step": "*", "action": "RELEASE_ORPHAN_RESERVATION",
                        "reason": "reserved=%d > running=%d" % (led.doc["budget"]["reserved"], running)})
        led.doc["budget"]["reserved"] = running
    if led.doc["budget"]["used"] > led.doc["budget"]["max"]:
        problems.append({"step": "*", "problem": "BUDGET_OVER_USED"})
    led.event("RECONCILE", actions=len(actions), manual=len(manual))
    led.save()
    result = {"schema": "agenthub.recovery.report/1", "project": str(project),
              "actions": actions, "manual": manual, "problems": problems,
              "budget": dict(led.doc["budget"]),
              "counts": _counts(led.doc["steps"]),
              "can_auto_resume": not manual and not problems and
              not any(a["action"] == "WAIT_PROCESS" for a in actions),
              "rule": "UNCERTAIN 永不自动重放；无产物不得标 COMPLETED；预算只释放一次"}
    (led.project / "results").mkdir(exist_ok=True)
    (led.project / "results" / "recovery_report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _counts(steps) -> dict:
    out = {}
    for s in steps:
        out[s.get("status")] = out.get(s.get("status"), 0) + 1
    return out


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="C01 reconcile an AgentHub project ledger")
    p.add_argument("project")
    args = p.parse_args(argv)
    print(json.dumps(reconcile(args.project), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
