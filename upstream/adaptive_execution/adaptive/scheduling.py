"""Multi-project priority, concurrency and resource occupancy.

The governor is the only place that limits how many projects and how many
model launches run at once.  A project failure is isolated: it never stops
another project's branch.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager


class ResourceGovernor:
    def __init__(self, *, model_concurrency: int = 1, project_concurrency: int = 1):
        if int(model_concurrency) < 1 or int(project_concurrency) < 1:
            raise ValueError("concurrency limits must be >= 1")
        self.model_concurrency = int(model_concurrency)
        self.project_concurrency = int(project_concurrency)
        self._model_slots = threading.BoundedSemaphore(self.model_concurrency)
        self._lock = threading.Lock()
        self._model_in_flight = 0
        self._model_peak = 0
        self._model_total = 0
        self._wait_seconds = 0.0

    @contextmanager
    def model_slot(self, label: str = ""):
        started = time.monotonic()
        self._model_slots.acquire()
        with self._lock:
            self._model_in_flight += 1
            self._model_peak = max(self._model_peak, self._model_in_flight)
            self._model_total += 1
            self._wait_seconds += time.monotonic() - started
        try:
            yield
        finally:
            with self._lock:
                self._model_in_flight -= 1
            self._model_slots.release()

    def stats(self) -> dict:
        with self._lock:
            return {
                "model_concurrency": self.model_concurrency,
                "project_concurrency": self.project_concurrency,
                "model_launches_total": self._model_total,
                "model_peak_in_flight": self._model_peak,
                "model_slot_wait_seconds": round(self._wait_seconds, 3),
            }


def run_projects(jobs: list, governor: ResourceGovernor) -> list:
    """Run one callable per project, ordered by priority, isolated by project.

    ``jobs`` is a list of ``{"name", "priority", "run": callable}``.  Higher
    priority starts first; at most ``project_concurrency`` run at once.  An
    exception in one job becomes an ERROR result and does not cancel others.
    """
    ordered = sorted(jobs, key=lambda job: (-int(job.get("priority", 0)),
                                            str(job.get("name") or "")))
    results = []
    with ThreadPoolExecutor(max_workers=governor.project_concurrency,
                            thread_name_prefix="ah-adaptive-proj") as pool:
        futures = {}
        for job in ordered:
            futures[pool.submit(job["run"])] = job
        for future in as_completed(futures):
            job = futures[future]
            try:
                payload = future.result()
                results.append({"name": job.get("name"), "priority": job.get("priority"),
                                "status": "RETURNED", "result": payload})
            except Exception as exc:  # isolated per project
                results.append({"name": job.get("name"), "priority": job.get("priority"),
                                "status": "ERROR",
                                "error": "%s: %s" % (type(exc).__name__, exc)})
    order = {str(job.get("name")): int(job.get("priority", 0)) for job in ordered}
    results.sort(key=lambda item: (-order.get(item["name"], 0), str(item["name"])))
    return results
