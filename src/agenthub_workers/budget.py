"""Durable per-attempt launch budget records.

The budget is counted in client launches, not money or model tokens.  A
reservation is made before any broker request.  Only a broker-confirmed start
converts it to a consumed launch.  A started-but-unknown execution keeps its
consumed launch and cannot be replayed.
"""

from __future__ import annotations

from pathlib import Path

import time

from .ids import attempt_key
from .storage import atomic_write_json, path_lock, read_json, utc_now


class BudgetError(RuntimeError):
    pass


class BudgetLedger:
    ceiling = 8

    def __init__(self, run_root, max_launches, *, test_only=True):
        if type(max_launches) is not int or max_launches < 0 or max_launches > self.ceiling:
            raise BudgetError(f"max_launches must be an integer between 0 and {self.ceiling}")
        self.path = Path(run_root) / "budget.json"
        self.max_launches = max_launches
        self.test_only = test_only

    def _load(self):
        document = read_json(self.path)
        if document is None:
            document = {
                "schema": "agenthub.worker-budget/1",
                "unit": "launches",
                "max_launches": self.max_launches,
                "reserved": 0,
                "consumed": 0,
                "released": 0,
                "records": {},
                "test_only": bool(self.test_only),
                "updated_at": utc_now(),
            }
        if document.get("max_launches") != self.max_launches:
            raise BudgetError("budget max_launches cannot change for an existing attempt")
        return document

    def _save(self, document):
        document["updated_at"] = utc_now()
        atomic_write_json(self.path, document)

    def record(self, task):
        with path_lock(self.path):
            document = self._load()
            return document["records"].get(attempt_key(task))

    def reserve(self, task):
        key = attempt_key(task)
        with path_lock(self.path):
            document = self._load()
            existing = document["records"].get(key)
            if existing:
                return {"state": "IDEMPOTENT", "record": existing,
                        "snapshot": self._snapshot(document)}
            if self.max_launches <= 0:
                raise BudgetError("BUDGET_EXHAUSTED")
            if document["reserved"] + document["consumed"] >= self.max_launches:
                raise BudgetError("BUDGET_EXHAUSTED")
            record = {
                "attempt_key": key,
                "state": "RESERVED",
                "reserved_at": utc_now(),
                "consumed_at": None,
                "released_at": None,
                "reason": None,
            }
            document["records"][key] = record
            document["reserved"] += 1
            self._save(document)
            return {"state": "RESERVED", "record": record,
                    "snapshot": self._snapshot(document)}

    def consume(self, task, *, reason="BROKER_CONFIRMED_START"):
        key = attempt_key(task)
        with path_lock(self.path):
            document = self._load()
            record = document["records"].get(key)
            if record is None:
                raise BudgetError("attempt has no reservation")
            if record["state"] == "CONSUMED":
                return {"state": "IDEMPOTENT", "record": record,
                        "snapshot": self._snapshot(document)}
            if record["state"] != "RESERVED":
                raise BudgetError("attempt reservation is not live")
            record["state"] = "CONSUMED"
            record["consumed_at"] = utc_now()
            record["reason"] = reason
            document["reserved"] -= 1
            document["consumed"] += 1
            self._save(document)
            return {"state": "CONSUMED", "record": record,
                    "snapshot": self._snapshot(document)}

    def release(self, task, *, reason):
        key = attempt_key(task)
        with path_lock(self.path):
            document = self._load()
            record = document["records"].get(key)
            if record is None:
                raise BudgetError("attempt has no reservation")
            if record["state"] == "CONSUMED":
                # Unknown or failed after a start still consumed the launch.
                return {"state": "CONSUMED_NOT_RELEASED", "record": record,
                        "snapshot": self._snapshot(document)}
            if record["state"] == "RELEASED":
                return {"state": "IDEMPOTENT", "record": record,
                        "snapshot": self._snapshot(document)}
            if record["state"] != "RESERVED":
                raise BudgetError("attempt reservation is not live")
            record["state"] = "RELEASED"
            record["released_at"] = utc_now()
            record["reason"] = reason
            document["reserved"] -= 1
            document["released"] += 1
            self._save(document)
            return {"state": "RELEASED", "record": record,
                    "snapshot": self._snapshot(document)}

    def reconcile_stale(self, *, older_than_seconds: int = 900):
        """Release reservations whose attempt never started.

        A crash between reserve() and the broker-confirmed start leaves a
        RESERVED record forever; with max_launches=1 the whole run is blocked.
        This is explicit and auditable: it never touches CONSUMED records, so
        an actually-started launch is still never replayed.
        """
        from datetime import datetime, timezone
        cutoff = time.time() - max(1, int(older_than_seconds))
        with path_lock(self.path):
            document = self._load()
            released = []
            for key, record in list(document["records"].items()):
                if record.get("state") != "RESERVED":
                    continue
                try:
                    stamp = datetime.fromisoformat(str(record.get("reserved_at")))
                    moment = stamp.timestamp()
                except (TypeError, ValueError):
                    moment = 0
                if moment > cutoff:
                    continue
                record["state"] = "RELEASED"
                record["released_at"] = utc_now()
                record["reason"] = "STALE_RESERVATION_RECONCILED"
                document["reserved"] -= 1
                document["released"] += 1
                released.append(key)
            if released:
                self._save(document)
            return {"released": released, "snapshot": self._snapshot(document)}

    def snapshot(self):
        with path_lock(self.path):
            return self._snapshot(self._load())

    @staticmethod
    def _snapshot(document):
        return {
            "schema": document["schema"],
            "unit": "launches",
            "max_launches": document["max_launches"],
            "reserved": document["reserved"],
            "consumed": document["consumed"],
            "released": document["released"],
            "available": max(0, document["max_launches"] - document["consumed"] - document["reserved"]),
            "records": document["records"],
        }
