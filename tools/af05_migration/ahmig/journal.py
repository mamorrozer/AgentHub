# -*- coding: utf-8 -*-
"""Append-only migration journal: the resume/rollback source of truth.

One JSON object per line, fsynced.  A crash can only lose the *tail*, never
rewrite history, so replay is always "prefix + continue", never "guess".
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import fsutil
from .errors import Refusal

JOURNAL_REL = ".ahmig/JOURNAL.jsonl"
STATE_REL = ".ahmig/STATE.json"
SCHEMA = "agenthub.af05.journal/1"


class Journal:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.path = self.root / JOURNAL_REL
        self.events: list[dict] = []
        self.seq = 0
        if self.path.is_file():
            self._load()

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    self.events.append(json.loads(line))
                    self.seq = max(self.seq, int(self.events[-1].get("seq", 0)))
        except (ValueError, OSError) as exc:
            raise Refusal("E_JOURNAL_CORRUPT", "迁移日志损坏", {"path": str(self.path),
                                                             "error": str(exc)},
                          stage="resume")

    def append(self, stage: str, *, unit: str | None = None, detail=None, **extra) -> dict:
        self.seq += 1
        event = {"schema": SCHEMA, "seq": self.seq, "ts": fsutil.now_iso(),
                 "stage": stage, "unit": unit, "detail": detail or {}}
        event.update(extra)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False, sort_keys=True)
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.events.append(event)
        return event

    # ------------------------------------------------------------- queries
    def tail(self) -> list[dict]:
        """Events of the *current* run: everything after the last RUN_BEGIN.

        Without this, a second migration after a rollback would see the previous
        run's COMPLETE/SNAPSHOT and either refuse to start or skip its snapshot.
        """
        start = 0
        for index, event in enumerate(self.events):
            if event["stage"] == "RUN_BEGIN":
                start = index + 1
        return self.events[start:]

    def begin(self) -> dict | None:
        found = None
        for event in self.events:
            if event["stage"] == "RUN_BEGIN":
                found = event
        return found

    def _terminal(self) -> str | None:
        for event in reversed(self.tail()):
            if event["stage"] in ("COMPLETE", "ROLLBACK_DONE"):
                return event["stage"]
        return None

    def completed(self) -> bool:
        return self._terminal() == "COMPLETE"

    def rolled_back(self) -> bool:
        return self._terminal() == "ROLLBACK_DONE"

    def unit_stage(self, unit: str) -> str:
        stage = "NONE"
        for event in self.tail():
            if event.get("unit") != unit:
                continue
            stage = event["stage"]
            if stage in ("UNIT_DONE", "UNIT_SKIPPED"):
                return stage
            if stage == "UNIT_FAILED":
                return stage
        return stage

    def unit_results(self) -> list[dict]:
        out = []
        for event in self.tail():
            if event["stage"] == "UNIT_DONE":
                out.append(event["detail"])
        return out

    def created_files(self) -> list[dict]:
        rows = []
        for event in self.tail():
            if event["stage"] == "UNIT_APPLIED":
                for item in (event["detail"].get("created") or []):
                    rows.append(item if isinstance(item, dict) else {"rel": str(item)})
        return rows

    def failed_unit(self) -> str | None:
        for event in reversed(self.tail()):
            if event["stage"] == "UNIT_FAILED":
                return event.get("unit")
            if event["stage"] in ("UNIT_DONE", "COMPLETE"):
                return None
        return None

    def last_stage(self) -> str | None:
        return self.events[-1]["stage"] if self.events else None

    def snapshot(self) -> dict | None:
        for event in self.tail():
            if event["stage"] == "SNAPSHOT_VERIFIED":
                return event["detail"]
        return None

    def read_state(self) -> dict:
        return fsutil.read_json(self.root / STATE_REL) or {}

    def write_state(self, payload: dict) -> None:
        payload = dict(payload)
        payload.setdefault("schema", "agenthub.af05.state/1")
        payload["updated_at"] = fsutil.now_iso()
        fsutil.atomic_write_json(self.root / STATE_REL, payload)


def crash_point(name: str) -> None:
    """Test-only: simulate power loss exactly at a named boundary."""
    if os.environ.get("AHMIG_TEST_MODE") != "1":
        return
    if os.environ.get("AHMIG_CRASH_POINT", "").strip() == name:
        os._exit(9)


def maybe_fail(name: str) -> None:
    if os.environ.get("AHMIG_TEST_MODE") != "1":
        return
    if os.environ.get("AHMIG_FAIL_POINT", "").strip() == name:
        raise Refusal("E_INJECTED_FAILURE", "注入的迁移失败", {"point": name},
                      stage="apply")
