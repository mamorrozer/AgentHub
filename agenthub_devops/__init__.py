# -*- coding: utf-8 -*-
"""S09 — AgentHub self-development and multi-AI engineering collaboration.

``agenthub_devops`` is a *management* layer on top of the existing N04
workflow layer and L04 collaboration runtime.  It never starts a scheduler,
never keeps a second task-state ledger, and never pushes a repository:

* split one development goal into module tasks with ownership and contracts;
* give every developer an isolated workspace from one frozen baseline
  (independent copy or git worktree);
* register candidate patches, verify their hashes and dry-run their merge;
* detect file, baseline and interface conflicts before anything is integrated;
* produce exactly one merge plan for exactly one integrator;
* never re-dispatch a finished task, only draft repairs for failed ones;
* cancel tasks, freeze stages and enforce a single writer on the release dir;
* emit a short brief for humans/ChatGPT and a complete task book for a new
  conversation;
* run a pre-release exclusion check on sources, dependencies, runtime data and
  credentials.

Nothing here talks to a model: developers are driven by the caller (an AI
session, a human, or the synthetic demo).
"""

__version__ = "0.3.0-s09"

__all__ = [
    "util", "compat", "schema", "split", "isolation", "patches", "interfaces",
    "conflicts", "merge", "lifecycle", "repair", "preflight", "report", "ui",
    "gate", "cli",
]
