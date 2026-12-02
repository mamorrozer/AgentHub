"""Bounded repair policy: how many repairs, how much budget, when to stop.

The policy is data only.  Enforcement happens in ``orchestrator`` and is
backed by the reused plan_store launch budget, so a limit can never be
bypassed by editing this object at runtime without changing the recorded
launches.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class RepairPolicy:
    max_repairs: int = 3
    max_model_launches: int = 6
    max_wall_seconds: int = 900
    max_consecutive_same_signature: int = 2
    max_new_tests: int = 1
    require_regression: bool = True
    allow_add_regression_tests: bool = True
    allow_test_edits: bool = False
    require_new_test_red_on_baseline: bool = True
    test_timeout_seconds: int = 180
    repair_timeout_seconds: int = 300
    project_concurrency: int = 1
    model_concurrency: int = 1
    priority: int = 5
    # An UNCERTAIN launch is never replayed; it must be reconciled first.
    replay_uncertain: bool = False
    require_source_change: bool = True

    def __post_init__(self):
        errors = []
        for name in ("max_repairs", "max_model_launches", "max_wall_seconds",
                     "max_consecutive_same_signature", "max_new_tests",
                     "test_timeout_seconds", "repair_timeout_seconds",
                     "project_concurrency", "model_concurrency", "priority"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append("%s must be an integer" % name)
            elif name in ("max_model_launches", "max_wall_seconds",
                          "max_consecutive_same_signature", "project_concurrency",
                          "model_concurrency", "test_timeout_seconds",
                          "repair_timeout_seconds") and value < 1:
                errors.append("%s must be >= 1" % name)
            elif name in ("max_repairs", "max_new_tests") and value < 0:
                errors.append("%s must be >= 0" % name)
        if self.replay_uncertain:
            errors.append("replay_uncertain: UNCERTAIN launches may never be replayed "
                          "automatically; reconcile them by hand instead")
        if errors:
            raise PolicyError("; ".join(errors))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict) -> "RepairPolicy":
        known = {f for f in cls.__dataclass_fields__}
        unknown = sorted(set(payload or {}) - known)
        if unknown:
            raise PolicyError("unknown policy fields: %s" % unknown)
        return cls(**payload)


@dataclass
class BudgetView:
    """Snapshot of the reused launch budget at decision time."""

    launches_used: int = 0
    launches_reserved: int = 0
    launches_total: int = 0
    repairs_used: int = 0
    wall_seconds: float = 0.0
    signature_repeats: int = 0

    @property
    def launches_remaining(self) -> int:
        return max(0, int(self.launches_total) - int(self.launches_used) - int(self.launches_reserved))


@dataclass
class StopDecision:
    stop: bool
    reason: str = ""
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"stop": self.stop, "reason": self.reason, "detail": self.detail}


def evaluate(policy: RepairPolicy, budget: BudgetView) -> StopDecision:
    """Decide whether another repair round may start."""
    if budget.wall_seconds >= policy.max_wall_seconds:
        return StopDecision(True, "STOPPED_TIMEOUT", {
            "wall_seconds": round(budget.wall_seconds, 1),
            "max_wall_seconds": policy.max_wall_seconds})
    if budget.repairs_used >= policy.max_repairs:
        return StopDecision(True, "STOPPED_MAX_REPAIRS", {
            "repairs_used": budget.repairs_used,
            "max_repairs": policy.max_repairs})
    if budget.signature_repeats >= policy.max_consecutive_same_signature:
        return StopDecision(True, "PAUSED_REPEATED_FAILURE", {
            "signature_repeats": budget.signature_repeats,
            "limit": policy.max_consecutive_same_signature})
    if budget.launches_remaining < 1:
        return StopDecision(True, "STOPPED_BUDGET", {
            "used": budget.launches_used,
            "reserved": budget.launches_reserved,
            "total": budget.launches_total})
    return StopDecision(False)

