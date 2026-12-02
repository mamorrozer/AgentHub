"""B01 — single-worker fast path with an explicit, inspectable rule table.

AgentHub already has *advice* layers (``personal/routing.py``, ``engine/router.py``)
but no executable decision that a caller can assert on.  This module is the
executable reference: a fixed rule table, a declared cost model, and an explicit
override, so a regression test can pin the route instead of guessing.

Route meanings
--------------
``local``        no model call at all (deterministic operation)
``reuse_plan``   user already supplied the plan; zero planning calls
``fastpath``     one worker, one model call, no planner
``dag``          planner + parallel steps (only when the shape really needs it)

The cost model constants are *assumptions for comparison*, not measurements.
Any speed statement from this module must be labelled "predicted".
"""
from __future__ import annotations

from dataclasses import dataclass, field

SCHEMA = "agenthub.effops.fastpath/1"

ROUTES = ("local", "reuse_plan", "fastpath", "dag", "blocked")

# Declared cost model (seconds).  Used for relative comparison only.
FIXED_COST = {
    "local": {"model_calls": 0, "startup_seconds": 0.0, "handoff_seconds": 0.0},
    "reuse_plan": {"model_calls": 0, "startup_seconds": 0.0, "handoff_seconds": 0.0},
    "fastpath": {"model_calls": 1, "startup_seconds": 2.0, "handoff_seconds": 0.0},
    "dag": {"model_calls": 1, "startup_seconds": 8.0, "handoff_seconds": 4.0},
    # G01: zero budget must never be represented as a one-call route.  A blocked
    # task keeps acceptance_required=True; saving quota may not skip QA.
    "blocked": {"model_calls": 0, "startup_seconds": 0.0, "handoff_seconds": 0.0},
}

DETERMINISTIC_OPS = {"format", "read", "list", "hash", "lint", "status", "copy", "grep",
                     # Executing an already-existing test/verify command is
                     # zero-model.  authoring a test is not (see NON_LOCAL_KINDS).
                     "test_run", "tests_run", "verify_run", "benchmark_run"}
# G01: a "read" tag only describes an input.  It does not turn work that needs
# judgement (fix/review/test/design/...) into a deterministic zero-model op.
# A kind outside this set may still be promoted to local by tag evidence.
NON_LOCAL_KINDS = {"fix", "build", "write", "edit", "create", "delete",
                   "refactor", "patch", "implement", "migrate", "review",
                   "test", "tests", "debug", "design", "analyze", "audit",
                   "optimize", "verify"}
HIGH_RISK = {"high", "critical"}
# Kinds whose *name* is ambiguous: they are local only when the caller proves
# the operation executes an existing suite rather than authoring a new one.
AMBIGUOUS_EXECUTION_KINDS = {"test", "tests", "verify", "analyze"}


@dataclass
class Task:
    task_id: str
    kind: str                        # formatting | read | fix | build | test | review
    modules: int = 1
    files_touched: int = 1
    independent_tracks: int = 1
    dependency_depth: int = 1
    risk: str = "low"
    has_user_plan: bool = False
    needs_review: bool = False
    shared_write_target: bool = False
    budget_calls_left: int | None = None
    notes: str = ""
    tags: list = field(default_factory=list)
    # Set by the caller only when an existing test/verify command will be run.
    run_only: bool = False


@dataclass
class Route:
    route: str
    model_calls: int
    reasons: list
    acceptance_required: bool = True
    override: bool = False

    def as_dict(self) -> dict:
        return {"schema": SCHEMA + ".route", "route": self.route,
                "model_calls": self.model_calls, "reasons": self.reasons,
                "acceptance_required": self.acceptance_required,
                "override": self.override}


def decide(task: Task, *, override: str | None = None) -> Route:
    if override:
        if override not in ROUTES:
            raise ValueError("unknown override %r" % override)
        return Route(override, FIXED_COST[override]["model_calls"],
                     ["explicit override"], override=True)

    if task.has_user_plan:
        return Route("reuse_plan", 0, ["user supplied the plan; no planner call"])
    # G01 fix #4: kind is authoritative.  Tags may add evidence only for
    # non-mutating kinds, so a fix with tags=["read"] stays on a model route.
    if task.kind in DETERMINISTIC_OPS:
        return Route("local", 0, ["deterministic operation; no model needed"])
    # Review G: "test"/"verify"/"analyze" alone do not prove determinism.  They
    # are local only when run_only is set by the caller (existing command).
    if task.kind in AMBIGUOUS_EXECUTION_KINDS and task.run_only:
        return Route("local", 0, ["existing test/verify command; no model needed"])
    if task.kind not in NON_LOCAL_KINDS and any(op in task.tags for op in DETERMINISTIC_OPS):
        return Route("local", 0, ["deterministic operation (tag evidence); no model needed"])

    reasons = []
    needs_dag = False
    if task.risk in HIGH_RISK:
        needs_dag = True
        reasons.append("risk=%s needs review gate" % task.risk)
    if task.needs_review:
        needs_dag = True
        reasons.append("explicit review requirement")
    if task.modules >= 2 and task.independent_tracks >= 2:
        needs_dag = True
        reasons.append("%d modules with %d parallel tracks" % (task.modules, task.independent_tracks))
    if task.dependency_depth >= 3:
        needs_dag = True
        reasons.append("dependency depth %d" % task.dependency_depth)
    if task.shared_write_target and task.independent_tracks >= 2:
        needs_dag = True
        reasons.append("shared write target needs a single owner step")

    # G01 fix #3: zero budget is not a reason to report a one-call route.
    # High-risk work stays blocked with its quality gate intact; no downgrade
    # to fastpath and no "free" model call may be claimed.
    if task.budget_calls_left is not None and task.budget_calls_left <= 0:
        return Route("blocked", 0, reasons + [
            "zero model-call budget; quality gate retained, no model call claimed"])

    if not needs_dag:
        return Route("fastpath", 1, reasons + ["single objective; one worker is enough"])

    if task.budget_calls_left is not None and task.budget_calls_left < _dag_calls(task):
        # G01: a positive but sub-DAG budget may use a single worker, but the
        # quality gate is not waived and the reduced model-call count is explicit.
        return Route("fastpath", 1, reasons + ["budget cannot cover a planner call"])
    return Route("dag", _dag_calls(task), reasons)


def _dag_calls(task: Task) -> int:
    steps = max(2, min(task.modules, task.independent_tracks))
    return 1 + steps          # one planner call + one call per parallel step


def predicted_seconds(task: Task, route: Route, *, step_seconds: float = 8.0) -> float:
    cost = FIXED_COST[route.route]
    checks = 1.0 if route.acceptance_required else 0.0
    if route.route == "dag":
        steps = max(1, min(task.modules, task.independent_tracks))
        work = step_seconds * max(1, task.dependency_depth) + (steps // 2) * step_seconds
    elif route.route == "fastpath":
        work = step_seconds * max(1, task.dependency_depth)
    else:
        work = 0.5
    return round(cost["startup_seconds"] + cost["handoff_seconds"] + work + checks, 2)


def compare(task: Task) -> dict:
    """Predicted critical-path seconds for the chosen route vs the alternatives."""
    chosen = decide(task)
    alternatives = {}
    for route_name in ("fastpath", "dag"):
        if route_name == chosen.route:
            continue
        alternatives[route_name] = predicted_seconds(task, Route(route_name, FIXED_COST[route_name]["model_calls"], []))
    return {"schema": SCHEMA + ".comparison", "task_id": task.task_id,
            "chosen": chosen.as_dict(), "chosen_predicted_seconds": predicted_seconds(task, chosen),
            "alternatives_predicted_seconds": alternatives,
            "evidence_kind": "PREDICTED_NOT_MEASURED"}


REGRESSION_SET = [
    Task("fmt", "formatting", tags=["format"]),
    Task("read-file", "read", tags=["read"]),
    Task("fix-one", "fix", modules=1, files_touched=1, dependency_depth=1),
    Task("kvstore", "build", modules=3, independent_tracks=3, dependency_depth=3, needs_review=True),
    Task("protocol-test", "test", modules=2, independent_tracks=2, risk="medium"),
    Task("user-plan", "build", modules=4, has_user_plan=True),
]


def evaluate_suite(tasks=None) -> dict:
    tasks = tasks or REGRESSION_SET
    rows = []
    for task in tasks:
        route = decide(task)
        rows.append({"task_id": task.task_id, "kind": task.kind, "route": route.route,
                     "model_calls": route.model_calls,
                     "acceptance_required": route.acceptance_required,
                     "reasons": route.reasons})
    return {"schema": SCHEMA + ".suite", "routes": rows,
            "summary": {route: sum(1 for r in rows if r["route"] == route) for route in ROUTES}}
