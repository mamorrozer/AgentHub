"""B05 — multi-project ready queue with priority, aging and hard limits.

``engine/plan_scheduler.py`` already has a ``ReadyQueue`` and a
``BoundedDagExecutor``; what it lacks is fairness across projects and explicit
per-client ceilings.  This module is the reference queue policy that can be
merged into that skeleton without a second scheduler:

* global and per-client concurrency ceilings are enforced at dispatch time;
* priority is honoured, but a task that waits too long is aged upward so a
  low-priority project cannot be starved by a busy one;
* a task is never enqueued twice (same ``task_id``), and re-enqueue attempts are
  reported instead of silently duplicated;
* tasks sharing a resource (same desktop, same workspace, same write target)
  are mutually exclusive — one at a time, no matter how many slots are free;
* cancelling a task removes it from the queue and from running bookkeeping,
  and wakes any waiter that was blocked on it;
* one blocked client does not stop independent tasks of other projects.
"""
from __future__ import annotations

from dataclasses import dataclass, field

SCHEMA = "agenthub.effops.dispatch-queue/1"


@dataclass
class Task:
    task_id: str
    project: str
    client: str
    duration: float = 1.0
    priority: int = 0                  # higher wins
    deps: tuple = ()
    resources: tuple = ()              # desktop / workspace / write target keys

    def as_dict(self) -> dict:
        return {"task_id": self.task_id, "project": self.project, "client": self.client,
                "duration": self.duration, "priority": self.priority,
                "deps": list(self.deps), "resources": list(self.resources)}


@dataclass
class QueueStats:
    enqueued: int = 0
    rejected_duplicates: list = field(default_factory=list)
    dispatched: int = 0
    completed: int = 0
    cancelled: list = field(default_factory=list)
    waits: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"schema": SCHEMA + ".stats", "enqueued": self.enqueued,
                "rejected_duplicates": self.rejected_duplicates,
                "dispatched": self.dispatched, "completed": self.completed,
                "cancelled": self.cancelled,
                "max_wait": round(max(self.waits.values()), 3) if self.waits else 0.0,
                "mean_wait": round(sum(self.waits.values()) / len(self.waits), 3) if self.waits else 0.0}


class ReadyQueue:
    def __init__(self, *, global_limit: int = 2, client_limits: dict | None = None,
                 aging_interval: float = 10.0, aging_step: int = 1):
        self.global_limit = global_limit
        self.client_limits = dict(client_limits or {})
        self.aging_interval = aging_interval
        self.aging_step = aging_step
        self.pending: dict[str, Task] = {}
        self.enqueued_at: dict[str, float] = {}
        self.running: dict[str, Task] = {}
        self.done: set[str] = set()
        self.busy_resources: dict[str, str] = {}
        self.stats = QueueStats()

    # ---- enqueue / cancel -------------------------------------------
    def enqueue(self, task: Task, now: float = 0.0) -> dict:
        if task.task_id in self.pending or task.task_id in self.running or task.task_id in self.done:
            self.stats.rejected_duplicates.append(task.task_id)
            return {"accepted": False, "code": "DUPLICATE_TASK", "task_id": task.task_id}
        self.pending[task.task_id] = task
        self.enqueued_at[task.task_id] = now
        self.stats.enqueued += 1
        return {"accepted": True, "code": "ENQUEUED", "task_id": task.task_id}

    def cancel(self, task_id: str) -> dict:
        task = self.pending.pop(task_id, None)
        running = self.running.pop(task_id, None)
        if not task and not running:
            return {"cancelled": False, "code": "NOT_FOUND"}
        resources = set((task or running).resources)
        for resource, holder in list(self.busy_resources.items()):
            if holder == task_id:
                self.busy_resources.pop(resource)
        self.stats.cancelled.append(task_id)
        woke = [other.task_id for other in self.pending.values()
                if resources and set(other.resources) & resources]
        return {"cancelled": True, "code": "CANCELLED", "was_running": bool(running),
                "woke_waiters": woke}

    # ---- dispatch ----------------------------------------------------
    def _effective_priority(self, task: Task, now: float) -> float:
        waited = now - self.enqueued_at.get(task.task_id, now)
        return task.priority + (waited / self.aging_interval) * self.aging_step

    def _client_free(self, client: str) -> bool:
        limit = self.client_limits.get(client)
        if limit is None:
            return True
        return sum(1 for t in self.running.values() if t.client == client) < limit

    def dispatch(self, now: float = 0.0) -> list[dict]:
        launched = []
        while len(self.running) < self.global_limit:
            ready = [t for t in self.pending.values()
                     if all(dep in self.done for dep in t.deps)]
            ready = [t for t in ready if self._client_free(t.client)]
            ready = [t for t in ready if not self._resource_conflict(t)]
            if not ready:
                break
            ready.sort(key=lambda t: (-self._effective_priority(t, now),
                                      self.enqueued_at.get(t.task_id, now), t.task_id))
            task = ready[0]
            self.pending.pop(task.task_id)
            self.running[task.task_id] = task
            for resource in task.resources:
                self.busy_resources[resource] = task.task_id
            self.stats.dispatched += 1
            self.stats.waits[task.task_id] = max(0.0, now - self.enqueued_at.get(task.task_id, now))
            launched.append({"task_id": task.task_id, "project": task.project,
                             "client": task.client, "at": round(now, 3),
                             "effective_priority": round(self._effective_priority(task, now), 3)})
        return launched

    def _resource_conflict(self, task: Task) -> bool:
        return any(resource in self.busy_resources for resource in task.resources)

    def complete(self, task_id: str, now: float = 0.0) -> dict:
        task = self.running.pop(task_id, None)
        if not task:
            return {"completed": False, "code": "NOT_RUNNING"}
        self.done.add(task_id)
        for resource, holder in list(self.busy_resources.items()):
            if holder == task_id:
                self.busy_resources.pop(resource)
        self.stats.completed += 1
        return {"completed": True, "task_id": task_id, "at": round(now, 3)}

    # ---- observability -----------------------------------------------
    def snapshot(self) -> dict:
        return {"schema": SCHEMA, "pending": sorted(self.pending), "running": sorted(self.running),
                "done": sorted(self.done), "global_limit": self.global_limit,
                "client_limits": self.client_limits,
                "busy_resources": dict(self.busy_resources),
                "stats": self.stats.as_dict()}


def simulate(tasks: list[Task], *, global_limit: int = 2, client_limits: dict | None = None,
             cancel_at: dict | None = None, aging_interval: float = 10.0,
             step: float = 1.0) -> dict:
    """Deterministic run: dispatch, advance the clock, complete the earliest task."""
    queue = ReadyQueue(global_limit=global_limit, client_limits=client_limits,
                       aging_interval=aging_interval)
    cancel_at = dict(cancel_at or {})
    for task in tasks:
        queue.enqueue(task, now=0.0)
    now = 0.0
    timeline: list[dict] = []
    finishing: dict[str, float] = {}
    guard = 0
    while (queue.pending or queue.running) and guard < 10_000:
        guard += 1
        for task_id, when in list(cancel_at.items()):
            if when <= now:
                timeline.append({"at": round(now, 3), "action": "cancel", **queue.cancel(task_id)})
                cancel_at.pop(task_id)
        for launch in queue.dispatch(now=now):
            timeline.append({"at": launch["at"], "action": "dispatch", "task_id": launch["task_id"]})
            finishing[launch["task_id"]] = now + queue.running[launch["task_id"]].duration
        if not finishing:
            if not queue.pending:
                break
            now += step
            continue
        next_finish = min(finishing.values())
        for task_id, when in list(finishing.items()):
            if when <= next_finish:
                timeline.append({"at": round(when, 3), "action": "complete", "task_id": task_id})
                queue.complete(task_id, now=when)
                finishing.pop(task_id)
        now = next_finish
    return {"schema": SCHEMA + ".simulation", "timeline": timeline,
            "makespan": round(now, 3), "snapshot": queue.snapshot(),
            "stats": queue.stats.as_dict()}


def baseline_metrics(result: dict) -> dict:
    stats = result["stats"]
    return {"makespan": result["makespan"], "dispatched": stats["dispatched"],
            "completed": stats["completed"], "mean_wait": stats["mean_wait"],
            "max_wait": stats["max_wait"], "duplicates": len(stats["rejected_duplicates"]),
            "cancelled": len(stats["cancelled"])}


def three_projects() -> list[Task]:
    return [
        Task("A1", "Alpha", "agy", duration=4, priority=2),
        Task("A2", "Alpha", "agy", duration=3, priority=1, deps=("A1",)),
        Task("B1", "Beta", "codex", duration=6, priority=5, resources=("desk-1",)),
        Task("B2", "Beta", "codex", duration=2, priority=4, resources=("desk-1",)),
        Task("C1", "Gamma", "local", duration=2, priority=0),
    ]
