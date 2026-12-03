# -*- coding: utf-8 -*-
"""S02 — AgentHub AI collaboration task centre.

A read-only aggregation layer plus a draft generator on top of the existing
N02 remote-task bridge and the N04 engineering workflow layer.

Design rules baked into this package:

* the N02 ledger and the N04 engineering workspace are opened **read only**;
* every write lands either in this module's own working directory
  (reports / plans / cancel requests / staged drafts) or in the draft inbox that
  the N02 config already names as the remote write-only channel;
* nothing here approves, runs, repairs or grants anything.  Those actions stay
  in ``agenthub-admin.cmd`` on a local console, and the page only ever shows the
  exact command and copies it to the clipboard for the operator.
"""

from __future__ import annotations

VERSION = "0.3.0-s02"
SCHEMA = "agenthub.taskcenter/1"
MODULE = "agenthub_task_center"


def identity() -> dict:
    return {
        "schema": SCHEMA,
        "module": MODULE,
        "version": VERSION,
        "writes": ["reports", "plans", "requests", "staged_drafts", "draft_inbox"],
        "forbidden": ["approve", "run", "reject", "reconcile", "repair", "grant", "budget"],
        "ledger_access": "read-only",
    }
