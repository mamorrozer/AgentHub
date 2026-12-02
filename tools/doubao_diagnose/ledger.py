# -*- coding: utf-8 -*-
"""Append-only fault ledger.

Purpose: stop the same failing client path from being retried over and over.
A dispatch is allowed when the dedupe key is new, when a *recovery token*
(config/recovery evidence) changed, or when a human explicitly acknowledges.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_COOLDOWN_SECONDS = 6 * 3600


class FaultLedger:
    def __init__(self, path, *, cooldown_seconds=DEFAULT_COOLDOWN_SECONDS):
        self.path = Path(path)
        self.cooldown_seconds = int(cooldown_seconds)

    # -- persistence -----------------------------------------------------
    def _load(self):
        if not self.path.is_file():
            return {"schema": "agenthub.fault-ledger/1", "entries": {}}
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"schema": "agenthub.fault-ledger/1", "entries": {},
                    "corrupt": True}
        if not isinstance(document, dict) or not isinstance(document.get("entries"), dict):
            return {"schema": "agenthub.fault-ledger/1", "entries": {}, "corrupt": True}
        document.setdefault("schema", "agenthub.fault-ledger/1")
        document.setdefault("entries", {})
        return document

    def _save(self, document):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(self.path)

    # -- policy ----------------------------------------------------------
    def decision(self, dedupe_key, *, recovery_token=None, manual_ack=False, now=None):
        """Return ``{allow, reason, occurrences, last_at, cooldown_remaining}``."""
        document = self._load()
        entry = document["entries"].get(dedupe_key)
        now_ts = time.time() if now is None else float(now)
        if entry is None:
            return {"allow": True, "reason": "NEW_FAULT", "occurrences": 0,
                    "last_at": None, "cooldown_remaining": 0}
        occurrences = int(entry.get("occurrences") or 1)
        if manual_ack:
            return {"allow": True, "reason": "HUMAN_ACK", "occurrences": occurrences,
                    "last_at": entry.get("last_at"), "cooldown_remaining": 0}
        if recovery_token and recovery_token != entry.get("recovery_token"):
            return {"allow": True, "reason": "RECOVERY_TOKEN_CHANGED",
                    "occurrences": occurrences, "last_at": entry.get("last_at"),
                    "cooldown_remaining": 0}
        last_ts = float(entry.get("last_ts") or 0)
        remaining = max(0, int(last_ts + self.cooldown_seconds - now_ts))
        if remaining > 0:
            return {"allow": False, "reason": "COOLDOWN_ACTIVE",
                    "occurrences": occurrences, "last_at": entry.get("last_at"),
                    "cooldown_remaining": remaining}
        return {"allow": False, "reason": "SAME_FAULT_NEEDS_NEW_EVIDENCE",
                "occurrences": occurrences, "last_at": entry.get("last_at"),
                "cooldown_remaining": 0}

    def record(self, dedupe_key, *, fault, detail_fingerprint=None,
               recovery_token=None, note=None, now=None):
        document = self._load()
        now_ts = time.time() if now is None else float(now)
        at = datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat()
        entry = document["entries"].get(dedupe_key) or {
            "fault": fault, "occurrences": 0, "first_at": at,
        }
        entry["occurrences"] = int(entry.get("occurrences") or 0) + 1
        entry["last_at"] = at
        entry["last_ts"] = now_ts
        entry["detail_fingerprint"] = detail_fingerprint
        entry["recovery_token"] = recovery_token
        if note:
            entry.setdefault("notes", []).append({"at": at, "note": str(note)[:200]})
        document["entries"][dedupe_key] = entry
        self._save(document)
        return entry

    def entries(self):
        return self._load()["entries"]
