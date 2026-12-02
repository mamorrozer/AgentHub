"""H02-aligned budget / result-status bridge.

H02 owns the durable quota lifecycle in ``tools/engineering_ops/quota_state``
(``RESERVED -> LAUNCHING -> STARTED -> SETTLED`` with outcomes ``consumed``,
``not_started`` and ``uncertain``).  Token-Saver does not own that ledger: the
AgentHub Controller reserves model calls.  What Token-Saver must do is speak
the same language and never *release* a reservation that may have been
launched.

This module therefore provides two things:

* ``classify_result`` - map a leaf result to the H02 outcome vocabulary.
* ``QuotaLifecycle`` - a duck-typed adapter for a real H02 ``QuotaState``
  object.  It uses ``begin_launch`` / ``confirm_started`` / ``uncertain`` /
  ``resolve`` when present and refuses to release after launch.

No network, credentials or file IO.  The module is safe to import before H02
is merged: it only inspects the object it is given.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

SCHEMA = "agenthub.token-saver.budget-view/1"
H02_OUTCOMES = ("consumed", "not_started", "uncertain")

_PRELAUNCH_MARKERS = (
    "PRELAUNCH",
    "PRE_LAUNCH",
    "QUOTA",
    "BUDGET",
    "FORBIDDEN",
    "POLICY",
    "NO_VERIFIED",
    "DISCOVERY",
    "NOT_STARTED",
)

_STATUS_ALIASES = {
    "DONE": "COMPLETED",
    "PASS": "COMPLETED",
    "SUCCESS": "COMPLETED",
    "OK": "COMPLETED",
    "ERROR": "FAILED",
    "TIMEOUT": "FAILED",
    "BLOCK": "BLOCKED",
}


def _normal_status(status: Any) -> str:
    text = str(status or "").strip().upper()
    return _STATUS_ALIASES.get(text, text)


def _looks_prelaunch(reason_code: Any) -> bool:
    code = str(reason_code or "").upper()
    return any(marker in code for marker in _PRELAUNCH_MARKERS)


def classify_result(
    status: Any,
    reason_code: Any = "",
    *,
    launched: bool = False,
    evidence: str = "",
    artifacts: Optional[list] = None,
) -> Dict[str, Any]:
    """Map a worker result to an H02 outcome without guessing a release.

    ``launched`` must be true once a process/session was actually started.
    A non-success result after launch is ``uncertain`` and can never be
    released automatically.  ``not_started`` requires a pre-launch reason
    **and** explicit evidence text; otherwise the conservative outcome is
    ``uncertain``.
    """
    st = _normal_status(status)
    if st == "COMPLETED":
        return {
            "schema": SCHEMA,
            "status": st,
            "outcome": "consumed",
            "release_allowed": False,
            "requires_manual_reconcile": False,
            "reason_code": "RESULT_CONSUMED",
            "evidence": evidence or "worker reported COMPLETED",
            "artifacts": list(artifacts or []),
            "note": "H02 outcome: consumed; reservation must be committed by its owner",
        }
    if st in ("FAILED", "BLOCKED", "CANCELLED", "UNCERTAIN", "UNKNOWN", "PAUSED_RECONCILE"):
        if (not launched) and _looks_prelaunch(reason_code) and evidence:
            return {
                "schema": SCHEMA,
                "status": st,
                "outcome": "not_started",
                "release_allowed": True,
                "requires_manual_reconcile": False,
                "reason_code": str(reason_code or "PRELAUNCH_BLOCK"),
                "evidence": evidence,
                "artifacts": list(artifacts or []),
                "note": "H02 outcome: not_started; release only with this explicit evidence",
            }
        return {
            "schema": SCHEMA,
            "status": st,
            "outcome": "uncertain",
            "release_allowed": False,
            "requires_manual_reconcile": True,
            "reason_code": str(reason_code or "LAUNCHED_RESULT_UNKNOWN"),
            "evidence": evidence or "non-success after launch; reconcile before any retry",
            "artifacts": list(artifacts or []),
            "note": "H02 outcome: uncertain; never release or replay automatically",
        }
    return {
        "schema": SCHEMA,
        "status": st,
        "outcome": "uncertain",
        "release_allowed": False,
        "requires_manual_reconcile": True,
        "reason_code": "UNRECOGNIZED_STATUS",
        "evidence": evidence or "unrecognized worker status %r" % (status,),
        "artifacts": list(artifacts or []),
        "note": "H02 outcome: uncertain; fail closed",
    }


class QuotaLifecycle:
    """Duck-typed adapter around an H02 ``QuotaState``-like object."""

    def __init__(self, quota: Any):
        self.quota = quota
        self.launched: Dict[str, bool] = {}

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        fn = getattr(self.quota, name, None)
        if fn is None:
            return None
        return fn(*args, **kwargs)

    def reserve(
        self,
        client: str,
        *,
        role: str = "implement",
        project: str = "",
        model: Optional[str] = None,
        request_key: str = "",
        entrypoint: str = "token_saver",
        operation_kind: str = "model_call",
        tier: Optional[str] = None,
        approval_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        fn = getattr(self.quota, "reserve", None)
        if fn is None:
            return {"ok": False, "code": "H02_RESERVE_UNAVAILABLE"}
        try:
            result = fn(client=client, role=role, entrypoint=entrypoint,
                        project=project, operation_kind=operation_kind,
                        request_key=request_key, model=model, tier=tier,
                        approval_id=approval_id)
        except TypeError:
            result = fn(client, role, entrypoint, project, operation_kind,
                        request_key, model)
        if isinstance(result, dict):
            rid = result.get("reservation_id") or result.get("id")
            if rid:
                self.launched[str(rid)] = False
            return result
        return {"ok": True, "reservation_id": result}

    def mark_launching(self, reservation_id: str) -> Dict[str, Any]:
        result = self._call("begin_launch", reservation_id)
        return {"ok": bool(isinstance(result, dict) and result.get("ok")), "result": result}

    def mark_started(self, reservation_id: str, *, evidence: str = "") -> Dict[str, Any]:
        result = self._call("confirm_started", reservation_id)
        ok = bool(isinstance(result, dict) and result.get("ok"))
        if ok:
            self.launched[str(reservation_id)] = True
        return {"ok": ok, "result": result}

    def mark_uncertain(self, reservation_id: str, *, evidence: str = "") -> Dict[str, Any]:
        result = self._call("uncertain", reservation_id)
        self.launched[str(reservation_id)] = True
        return {"ok": bool(isinstance(result, dict) and result.get("ok")),
                "result": result, "release_allowed": False}

    def settle(self, reservation_id: str, outcome: str, *, evidence: str = "",
               usage: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Settle a reservation following H02 rules.

        ``not_started`` is the only outcome that may release, and only before
        a launch.  ``uncertain`` never releases.
        """
        rid = str(reservation_id)
        launched = bool(self.launched.get(rid, False))
        if outcome not in H02_OUTCOMES:
            return {"ok": False, "code": "H02_UNKNOWN_OUTCOME", "outcome": outcome}
        has_resolve = getattr(self.quota, "resolve", None) is not None
        if has_resolve and outcome in ("consumed", "not_started") and not str(evidence).strip():
            return {"ok": False, "code": "H02_EVIDENCE_REQUIRED"}
        if outcome == "not_started":
            if launched:
                return {"ok": False, "code": "H02_RELEASE_AFTER_LAUNCH_FORBIDDEN"}
            resolve = getattr(self.quota, "resolve", None)
            if resolve is not None:
                result = resolve(rid, "not_started", evidence=evidence)
                return {"ok": bool(isinstance(result, dict) and result.get("ok")),
                        "via": "resolve", "result": result}
            release = getattr(self.quota, "release", None)
            if release is not None:
                result = release(rid, evidence)
                return {"ok": bool(isinstance(result, dict) and result.get("ok")),
                        "via": "release", "result": result}
            return {"ok": False, "code": "H02_RELEASE_UNAVAILABLE"}
        if outcome == "consumed":
            resolve = getattr(self.quota, "resolve", None)
            if resolve is not None:
                result = resolve(rid, "consumed", evidence=evidence)
                return {"ok": bool(isinstance(result, dict) and result.get("ok")),
                        "via": "resolve", "result": result}
            commit = getattr(self.quota, "commit", None)
            if commit is not None:
                result = commit(rid, usage=usage or {})
                return {"ok": bool(isinstance(result, dict) and result.get("ok")),
                        "via": "commit", "result": result}
            return {"ok": False, "code": "H02_COMMIT_UNAVAILABLE"}
        # uncertain
        result = self._call("uncertain", rid)
        return {"ok": bool(isinstance(result, dict) and result.get("ok")),
                "via": "uncertain", "result": result, "release_allowed": False}
