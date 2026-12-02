"""Exclusive desktop lock: only one worker may control one desktop at a time.

The lock is a file created with ``O_CREAT|O_EXCL`` so two processes cannot both
win the race.  A holder writes owner/pid/heartbeat data; a stale lock (older
than ``ttl_seconds`` on disk) can be taken over by renaming it atomically.
Release only removes a lock this owner still holds.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DesktopLock:
    def __init__(self, path, owner, *, ttl_seconds=120):
        self.path = Path(path)
        self.owner = owner
        self.ttl = int(ttl_seconds)
        self.held = False
        self.acquired_at = None

    def _payload(self):
        return {
            "schema": "agenthub.desktop-lock/1",
            "owner": self.owner,
            "pid": os.getpid(),
            "host": os.environ.get("COMPUTERNAME"),
            "acquired_at": self.acquired_at,
            "heartbeat_at": _now(),
            "ttl_seconds": self.ttl,
        }

    def try_acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = self.holder()
            age = self.age_seconds()
            if holder and age is not None and age > self.ttl:
                stale = self.path.with_suffix(".stale-%d" % int(time.time() * 1000))
                try:
                    os.replace(self.path, stale)
                except OSError:
                    return False, self.holder()
                try:
                    handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    return False, self.holder()
                else:
                    os.close(handle)
                self._after_create()
                return True, None
            return False, holder
        os.close(handle)
        self._after_create()
        return True, None

    def _after_create(self):
        self.acquired_at = _now()
        self.held = True
        self.path.write_text(json.dumps(self._payload(), ensure_ascii=False, indent=2),
                             encoding="utf-8")

    def heartbeat(self):
        if not self.held:
            return False
        self.path.write_text(json.dumps(self._payload(), ensure_ascii=False, indent=2),
                             encoding="utf-8")
        return True

    def release(self):
        if not self.held:
            return False
        holder = self.holder()
        if holder and holder.get("owner") != self.owner:
            self.held = False
            return False
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        self.held = False
        return True

    def holder(self):
        try:
            text = self.path.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            return None
        try:
            return json.loads(text)
        except ValueError:
            return {"owner": "unknown", "malformed": True}

    def age_seconds(self):
        try:
            return time.time() - self.path.stat().st_mtime
        except OSError:
            return None

    def __enter__(self):
        acquired, holder = self.try_acquire()
        if not acquired:
            raise TimeoutError("desktop is locked by %s" % (holder or {}).get("owner"))
        return self

    def __exit__(self, *exc):
        self.release()
