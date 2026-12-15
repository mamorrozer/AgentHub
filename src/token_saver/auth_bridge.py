"""H01-aligned authorization adapter for Token-Saver Codex handoff.

Contract established by RC1.1 and kept in RC1.2:

* ``security.forbid_codex=true`` is mandatory and re-applied on every config
  load.  It blocks Codex as Token-Saver's own model/command and blocks implicit
  worker selection.  It does not silently grant an external handoff; that path
  separately requires a per-run approval, ``allow_codex_worker=true`` and H01.
* A code task may reach Codex only when the user explicitly approves the
  handoff for this run (``codex_approved=true``) *and* the Hybrid allow is on,
  and the unified authorization decision point (H01,
  ``personal.authorization.decide``) also allows the handoff origin.

Token-Saver never executes Codex itself. It asks the AgentHub Controller to
execute a leaf step, while preserving Token-Saver as the true authorization
origin (``origin="token_saver"``). The Hybrid entrypoint does not change that
origin. When H01 is not
available, the handoff is denied; a local contract is not a production
authorization source.

This module is dependency-free (stdlib only) and never reads credentials.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional

SCHEMA = "agenthub.token-saver.codex-authorization/1"


def _decision(allowed: bool, code: str, reason: str, *, source: str = "NONE",
              extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "schema": SCHEMA,
        "allowed": bool(allowed),
        "code": code,
        "reason": reason,
        "auth_source": source,
        "origin": "token_saver",
        "entrypoint": "hybrid",
        "explicit_approval_required": True,
    }
    if extra:
        out.update(extra)
    return out


def _load_h01_decide(agenthub_root: Optional[str]) -> Optional[Callable[..., Dict[str, Any]]]:
    """Import the single authoritative H01 decision function, if installed."""
    if agenthub_root:
        root = str(Path(agenthub_root).resolve())
        if root not in sys.path:
            sys.path.insert(0, root)
    try:
        from personal.authorization import decide  # type: ignore
    except Exception:  # noqa: BLE001 - absence is expected before H01 merge
        return None
    return decide


def authorize_codex_handoff(
    *,
    agenthub_root: Optional[str] = None,
    backend: str = "hybrid",
    explicit_approval: bool = False,
    hybrid_allow: bool = False,
    forbid: bool = True,
    model: Optional[str] = None,
    project: Optional[str] = None,
    role: str = "implement",
    h01_decide: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return a decision dict for a Codex leaf handoff.

    Order matters: backend -> Hybrid allow -> per-run approval -> H01.  The
    mandatory forbid lock still blocks direct Token-Saver Codex commands and
    implicit selection; the explicit Controller handoff has its own H01 gate.
    """
    backend_l = str(backend or "").strip().lower()
    if backend_l not in ("agenthub", "hybrid"):
        return _decision(False, "NOT_EXTERNAL_BACKEND",
                         "Codex handoff requires execution_backend=agenthub|hybrid")
    if not hybrid_allow:
        return _decision(False, "HYBRID_ALLOW_DISABLED",
                         "agenthub_backend.allow_codex_worker is off; explicit approval is not enough")
    if not explicit_approval:
        return _decision(
            False,
            "EXPLICIT_APPROVAL_REQUIRED",
            "per-run codex_approved is required; a Hybrid allow or external_workers entry is not approval",
        )

    decide = h01_decide
    source = "H01"
    if decide is None:
        decide = _load_h01_decide(agenthub_root)
    if decide is None:
        return _decision(False, "H01_UNAVAILABLE",
                         "authoritative personal.authorization is unavailable; Codex handoff denied",
                         source="NONE")
    if not str(project or "").strip():
        return _decision(False, "PROJECT_REQUIRED",
                         "Codex handoff requires an explicit project path",
                         source="H01")

    try:
        decision = decide(
            client="codex",
            origin="token_saver",
            entrypoint="hybrid",
            model=model or "codex-local",
            role=role,
            project=project,
            allow_deferred_model=True,
        )
    except Exception as exc:  # noqa: BLE001 - fail closed
        return _decision(False, "H01_DECISION_ERROR",
                         "H01 decide() failed: %s: %s" % (type(exc).__name__, exc), source=source)
    if not isinstance(decision, dict) or not decision.get("allowed"):
        code = "H01_DENIED"
        if isinstance(decision, dict) and decision.get("code"):
            code = "H01_DENIED:%s" % decision.get("code")
        reason = "H01 denied Codex handoff"
        if isinstance(decision, dict) and decision.get("reason"):
            reason = str(decision.get("reason"))
        return _decision(False, code, reason, source=source,
                         extra={"h01_decision": decision if isinstance(decision, dict) else None})
    return _decision(
        True,
        "AUTHORIZED_H01" if forbid else "AUTHORIZED_H01_HYBRID_ALLOW",
        "explicit per-run approval and H01 authorization both allow the Controller handoff",
        source=source,
        extra={"h01_decision": decision, "model": model or "codex-local",
               "project": project or "", "role": role},
    )


def filter_external_workers(workers: Any, codex_allowed: bool) -> list:
    """Remove ``codex`` from a worker list unless authorization allows it.

    The function is deliberately case-insensitive and keeps unknown future
    workers untouched; only the Codex slot is gated here.
    """
    if not isinstance(workers, (list, tuple, set)):
        return []
    out = []
    for worker in workers:
        name = str(worker or "").strip()
        if not name:
            continue
        if "codex" in name.lower() and not codex_allowed:
            continue
        if name not in out:
            out.append(name)
    return out
