"""Adaptive repair + dynamic scheduling layer on top of AgentHub V1.3.

Public surface:

* :class:`RepairPolicy`            bounded repair limits (counts, budget, time)
* :class:`AdaptiveOrchestrator`    diagnose -> repair -> affected tests -> regression
* :func:`resume`                   reconcile an UNCERTAIN launch, then continue
* :class:`ResourceGovernor`        multi-project priority / concurrency
"""

from .policy import RepairPolicy, PolicyError, BudgetView, evaluate
from .scheduling import ResourceGovernor, run_projects
from .orchestrator import AdaptiveOrchestrator, resume

__all__ = [
    "RepairPolicy", "PolicyError", "BudgetView", "evaluate",
    "ResourceGovernor", "run_projects",
    "AdaptiveOrchestrator", "resume",
]
