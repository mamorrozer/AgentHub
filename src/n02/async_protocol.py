# -*- coding: utf-8 -*-
"""Schema v4: a bounded, multi-unit asynchronous Agent job declaration.

V4 is deliberately *not* an L0/L2 plan.  It records one Leader-issued job with
1-4 independent units, the exact bytes each unit may read, the exact artifacts
it must produce, and the execution tier.  The normal N02 intake still owns
project identity, path boundaries, approval binding and the task ledger; this
module only normalises and hashes the async portion.

Two tiers exist:

``SYNTHETIC``
    Every unit runs the repository's synthetic worker in an isolated test
    root.  It makes zero provider/model requests and is never acceptance
    evidence for a real model.

``OWNER_ONLINE``
    Declares a real domestic Agent.  N02 records the intent, but admission is
    BLOCKED until E02/E04 supply a production identity, cost and host-isolation
    authority adapter.  No network or model call happens here.
"""

from __future__ import annotations

import re
from pathlib import Path
from datetime import timedelta

from . import protocol as p

SCHEMA = "agenthub.async-job/1"
DRAFT_SCHEMA = p.SCHEMA_V4

TIER_SYNTHETIC = "SYNTHETIC"
TIER_ONLINE = "OWNER_ONLINE"
TIERS = (TIER_SYNTHETIC, TIER_ONLINE)

UNIT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
WORKER_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,31}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{1,79}$")
ARTIFACT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,158}$")
JOB_ID_RE = re.compile(r"^N02-[A-Z0-9][A-Z0-9-]{3,40}$")

RUNNER_MODES = ("ok", "sleep", "fail", "partial", "mismatch", "tree", "crash",
                "python_bundle", "python_check", "python_review",
                "repair_diagnose", "repair_propose", "repair_refine", "repair_accept", "host_team",
                "repair_repo_probe", "repair_repo_replan", "repair_repo_certify")

MAX_UNITS = 4
MAX_UNIT_INPUTS = 12
MAX_UNIT_ARTIFACTS = 10
MAX_TOTAL_ARTIFACTS = 24
MAX_PROMPT = 8000
MAX_DEADLINE_SECONDS = 3600
MIN_DEADLINE_SECONDS = 1
MAX_UNIT_TIMEOUT = 600


def _artifact_rel(value: str) -> str:
    if not isinstance(value, str):
        raise p.DraftError("ASYNC_ARTIFACT_TYPE", "expected artifact must be a string")
    text = value.strip().replace("\\", "/")
    if (not text or len(text) > 160 or not ARTIFACT_RE.match(text)
            or text.startswith("/") or any(part in ("", ".", "..") for part in text.split("/"))):
        raise p.DraftError(
            "ASYNC_ARTIFACT_PATH",
            "expected artifact must be a relative path without '.'/'..': %r" % value)
    return text


def repair_fingerprint(*, repository=False):
    """Bind the concrete test runner and its implementation into the approved prompt."""
    engine = Path(__file__).resolve().parents[1] / "engine"
    names = ["async_worker.py", "repair_goal.py"]
    if repository:
        names.extend(["repo_repair.py", "semantic_repair.py"])
    return ":".join(p.sha256_file(engine / name) for name in names)


def _repair_plan(root):
    """Discover all root test_<module>.py pairs, never silently truncate."""
    if root is None or not root.is_dir():
        raise p.DraftError("PROJECT_CONTENT_ROOT", "registered files directory required")
    tests = sorted(item.name for item in root.iterdir()
                   if item.name.startswith("test_") and item.name.endswith(".py"))
    if not tests or len(tests) * 2 > MAX_UNIT_INPUTS:
        raise p.DraftError("REPAIR_SCOPE", "expected 1-6 test_<module>.py pairs")
    sources = []
    for test in tests:
        source = test[5:]
        if (not re.fullmatch(r"[A-Za-z_]\w*\.py", source)
                or source.startswith("test_") or not (root / source).is_file()):
            raise p.DraftError("REPAIR_SCOPE", "every test needs a matching Python module")
        sources.append(source)
    paths = sorted(tests + sources)
    fingerprint = repair_fingerprint()

    def unit(role, outputs, objective, parents=()):
        return dict(unit_id=role, worker="synthetic", inputs=paths, prompt=f"{objective} [{fingerprint}]",
                    runner_mode="repair_" + role, expected_artifacts=outputs,
                    depends_on=list(parents))

    return [
        unit("diagnose", ["baseline.json"], "Record actual results of every project assertion"),
        unit("propose", ["proposal.json"], "Search minimal single-operator fixes"),
        unit("refine", ["candidate.json"], "Rework unresolved failures using baseline feedback",
             ("diagnose", "propose")),
        unit("accept", ["candidate.zip", "review.json", "changes.patch"], "Recheck original and candidate independently",
             ("diagnose", "propose", "refine")),
    ]


def plan_goal(goal, root=None):
    """Compile a supported goal into an ordinary bounded E05 DAG."""
    if not isinstance(goal, str):
        return None
    if goal.strip().casefold() in {"修复失败的 python 测试", "修复项目中失败的 python 测试",
                                   "fix failing python tests"}:
        # Preserve the original root-pair contract. If there is no such
        # suite, let the repository planner resolve package/test directories.
        if root and root.is_dir() and not any(root.glob("test_*.py")):
            return None
        return _repair_plan(root)
    match = re.fullmatch(r"(?:打包并校验 Python 源码|package Python sources)[:：](.+)", goal.strip())
    if not match:
        return None
    paths = sorted(part.strip() for part in re.split("[,，]", match[1]))
    if (not 1 <= len(paths) <= MAX_UNIT_INPUTS
            or len(set(path.casefold() for path in paths)) != len(paths)
            or not all(re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.py", path) for path in paths)):
        raise p.DraftError("PACKAGE_INPUTS", "expected distinct relative Python file names")

    def unit(name, artifact, prompt, dependencies=()):
        return {"unit_id": name, "worker": "synthetic", "inputs": paths,
                "prompt": prompt, "runner_mode": "python_" + name,
                "expected_artifacts": [artifact], "depends_on": list(dependencies)}

    return [
        unit("bundle", "sources.zip", "Build a deterministic Python source archive"),
        unit("check", "manifest.json", "Compile without execution and fingerprint each source"),
        unit("review", "acceptance.json", "Compare both outputs to the approved snapshot",
             ("bundle", "check")),
    ]


def _normalize_unit(raw, index: int, content_root, seen_units):
    if not isinstance(raw, dict):
        raise p.DraftError("ASYNC_UNIT_TYPE", "each unit must be an object")
    allowed = {"unit_id", "worker", "model", "prompt", "inputs", "expected_artifacts",
               "timeout_seconds", "depends_on", "runner_mode"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise p.DraftError("ASYNC_UNIT_UNKNOWN_FIELD",
                           "unit %d has unknown fields %s" % (index, unknown))
    unit_id = p._require_str(raw.get("unit_id"), "unit_id", 1, 32)
    if not UNIT_ID_RE.match(unit_id):
        raise p.DraftError("ASYNC_UNIT_ID",
                           "unit_id must match [A-Za-z][A-Za-z0-9_-]{0,31}")
    if unit_id in seen_units:
        raise p.DraftError("ASYNC_UNIT_DUPLICATE", "duplicate unit_id %r" % unit_id)
    worker = p._require_str(raw.get("worker"), "worker", 2, 32)
    if not WORKER_RE.match(worker):
        raise p.DraftError("ASYNC_WORKER_INVALID", "invalid worker %r" % worker)
    model = raw.get("model")
    if model is None:
        model = "synthetic/echo-v1" if worker == "synthetic" else ""
    model = p._require_str(model, "model", 1, 80)
    if worker == "synthetic" and model != "synthetic/echo-v1":
        raise p.DraftError("ASYNC_MODEL_INVALID", "synthetic worker requires its host model")
    if not MODEL_RE.match(model):
        raise p.DraftError("ASYNC_MODEL_INVALID", "invalid model %r" % model)
    prompt = p._require_str(raw.get("prompt"), "prompt", 1, MAX_PROMPT)

    inputs_raw = raw.get("inputs") or []
    if not isinstance(inputs_raw, list) or len(inputs_raw) > MAX_UNIT_INPUTS:
        raise p.DraftError("ASYNC_INPUTS",
                           "inputs must be an array of at most %d paths" % MAX_UNIT_INPUTS)
    inputs = []
    for item in inputs_raw:
        if not isinstance(item, str):
            raise p.DraftError("ASYNC_INPUT_TYPE", "input must be a project-relative path")
        inputs.append(p.scope_file(content_root, item))
    paths = [item["path"] for item in inputs]
    if len(set(paths)) != len(paths):
        raise p.DraftError("ASYNC_INPUT_DUPLICATE", "unit %s repeats an input" % unit_id)

    expected_raw = raw.get("expected_artifacts")
    if not isinstance(expected_raw, list) or not expected_raw:
        raise p.DraftError("ASYNC_ARTIFACTS",
                           "each unit needs at least one expected artifact")
    if len(expected_raw) > MAX_UNIT_ARTIFACTS:
        raise p.DraftError("ASYNC_ARTIFACTS",
                           "each unit may declare at most %d artifacts" % MAX_UNIT_ARTIFACTS)
    expected = [_artifact_rel(item) for item in expected_raw]
    if len(set(expected)) != len(expected):
        raise p.DraftError("ASYNC_ARTIFACT_DUPLICATE",
                           "unit %s repeats an expected artifact" % unit_id)

    timeout = raw.get("timeout_seconds", 120)
    if (not isinstance(timeout, int) or isinstance(timeout, bool)
            or not 1 <= timeout <= MAX_UNIT_TIMEOUT):
        raise p.DraftError("ASYNC_TIMEOUT",
                           "timeout_seconds must be 1-%d" % MAX_UNIT_TIMEOUT)

    depends = raw.get("depends_on") or []
    if not isinstance(depends, list) or any(not isinstance(item, str) for item in depends):
        raise p.DraftError("ASYNC_DEPENDS", "depends_on must be an array of unit ids")
    for dependency in depends:
        if dependency not in seen_units:
            raise p.DraftError(
                "ASYNC_DEPENDENCY_ORDER",
                "unit %s depends on %r which must appear earlier in the unit list"
                % (unit_id, dependency))

    mode = raw.get("runner_mode", "ok")
    if mode not in RUNNER_MODES:
        raise p.DraftError("ASYNC_RUNNER_MODE", "unknown runner_mode %r" % mode)

    return {
        "unit_id": unit_id,
        "worker": worker,
        "model": model,
        "prompt": prompt,
        "inputs": inputs,
        "expected_artifacts": expected,
        "timeout_seconds": timeout,
        "depends_on": list(depends),
        "runner_mode": mode,
    }


def normalize(raw: dict, *, project_root, project, moment):
    """Return a complete N02 payload for a V4 async draft.

    The top-level ``allowed_files``/``expected_artifacts`` are derived from the
    units, never trusted as a second declaration.  ``content_of`` for V4 excludes
    the wall-clock expiry so an idempotent retry seconds later is still the same
    request; the execution deadline is bound through ``deadline_seconds``.
    """
    allowed_top = {"schema", "task_id", "project_id", "goal", "constraints",
                   "async", "expires_at", "idempotency_key"}
    unknown = sorted(set(raw) - allowed_top)
    if unknown:
        raise p.DraftError("DRAFT_UNKNOWN_FIELD",
                           "async draft has fields outside the fixed structure: %s" % unknown)
    for required in ("task_id", "project_id", "goal", "async"):
        if required not in raw:
            raise p.DraftError("DRAFT_MISSING_FIELD", "async draft is missing %r" % required)

    task_id = p._require_str(raw["task_id"], "task_id", 8, 48)
    if not p.TASK_ID_RE.match(task_id):
        raise p.DraftError("TASK_ID_INVALID", "task_id must look like N02-XXXXXXXX (uppercase)")
    project_id = p._require_str(raw["project_id"], "project_id", 3, 40)
    if project_id != project["project_id"]:
        raise p.DraftError("PROJECT_ID_MISMATCH",
                           "draft project_id %r is not this project (%r)"
                           % (project_id, project["project_id"]))
    goal = p._require_str(raw["goal"], "goal", 1, 2000)
    constraints = p._string_list(raw.get("constraints") or [], "constraints",
                                 p.MAX_CONSTRAINTS, 1, 300)

    spec = raw["async"]
    if not isinstance(spec, dict):
        raise p.DraftError("ASYNC_SPEC_TYPE", "async must be an object")
    spec_allowed = {"schema", "execution_tier", "parent_job_id", "depth",
                    "rework_of", "deadline_seconds", "max_launches", "units"}
    unknown = sorted(set(spec) - spec_allowed)
    if unknown:
        raise p.DraftError("ASYNC_SPEC_UNKNOWN_FIELD",
                           "async has unknown fields %s" % unknown)
    if spec.get("schema") not in (None, SCHEMA):
        raise p.DraftError("ASYNC_SCHEMA", "async.schema must be %r" % SCHEMA)

    units_raw = spec.get("units")
    host_units = project.get("host_units")
    plan = host_units
    if not host_units and not project.get("repository_planning"):
        plan = plan_goal(goal, project_root / project["content_root"])
    if plan is None and "units" not in spec:
        from agenthub_orchestration.repo_execution import repair_intent, compile_repair
        if repair_intent(goal):
            plan = compile_repair(project_root / project["content_root"], goal)
    if plan is not None:
        if ("units" in spec and units_raw != plan) or constraints:
            raise p.DraftError("PACKAGE_PLAN", "goal requires its complete review plan")
        if "max_launches" in spec and spec["max_launches"] != len(plan):
            raise p.DraftError("ASYNC_LAUNCH_BUDGET", "goal requires the complete launch budget")
        units_raw = plan
    elif "units" not in spec:
        raise p.DraftError("GOAL_UNSUPPORTED", "provide units or a supported goal")
    if not isinstance(units_raw, list) or not 1 <= len(units_raw) <= MAX_UNITS:
        raise p.DraftError("ASYNC_UNITS", "units must contain 1-%d entries" % MAX_UNITS)

    content_root = project_root / project["content_root"]
    if not content_root.is_dir():
        raise p.DraftError("PROJECT_CONTENT_ROOT",
                           "project content root is missing: %s" % content_root)

    units = []
    seen_units = set()
    resolved = {}
    for index, item in enumerate(units_raw):
        unit = _normalize_unit(item, index, content_root, seen_units)
        if unit["runner_mode"] == "host_team" and not host_units:
            raise p.DraftError("TEAM_HOST_ONLY", "role selection requires a host plan")
        if plan is None and unit["runner_mode"].startswith(("python_", "repair_")):
            raise p.DraftError("PACKAGE_PLAN", "reserved modes require a complete goal plan")
        seen_units.add(unit["unit_id"])
        units.append(unit)
        for source in unit["inputs"]:
            previous = resolved.setdefault(source["path"], source)
            if previous != source:
                raise p.DraftError("INPUT_CHANGED", "source changed while planning")
    total_artifacts = sum(len(unit["expected_artifacts"]) for unit in units)
    if total_artifacts > MAX_TOTAL_ARTIFACTS:
        raise p.DraftError("ASYNC_ARTIFACTS",
                           "a job may declare at most %d artifacts" % MAX_TOTAL_ARTIFACTS)
    if sum(item["size"] for item in resolved.values()) > p.MAX_TOTAL_BYTES:
        raise p.DraftError("ASYNC_INPUTS_SIZE",
                           "job inputs exceed %d bytes total" % p.MAX_TOTAL_BYTES)

    # Only the host supplied E03 roster can use role-specific synthetic identities.
    workers = {"synthetic"} if host_units else {unit["worker"] for unit in units}
    tier = spec.get("execution_tier")
    if tier is None:
        tier = TIER_SYNTHETIC if workers == {"synthetic"} else TIER_ONLINE
    if tier not in TIERS:
        raise p.DraftError("ASYNC_TIER", "execution_tier must be one of %s" % (TIERS,))
    if tier == TIER_SYNTHETIC and workers != {"synthetic"}:
        raise p.DraftError("ASYNC_TIER_MISMATCH",
                           "SYNTHETIC jobs may only use the synthetic worker")
    if tier == TIER_ONLINE and "synthetic" in workers:
        raise p.DraftError("ASYNC_TIER_MISMATCH",
                           "OWNER_ONLINE jobs may not use the synthetic worker")

    parent = spec.get("parent_job_id")
    if parent is not None:
        parent = p._require_str(parent, "parent_job_id", 8, 48)
        if not JOB_ID_RE.match(parent):
            raise p.DraftError("ASYNC_PARENT_ID", "parent_job_id is not a job id")
    depth = spec.get("depth", 0)
    if (not isinstance(depth, int) or isinstance(depth, bool) or depth not in (0, 1)
            or (parent is None and depth != 0) or (parent is not None and depth != 1)):
        raise p.DraftError("ASYNC_DEPTH",
                           "depth must be 0 without a parent and 1 with one")
    rework = spec.get("rework_of")
    if rework is not None:
        rework = p._require_str(rework, "rework_of", 8, 48)
        if not JOB_ID_RE.match(rework):
            raise p.DraftError("ASYNC_REWORK_ID", "rework_of is not a job id")

    window = project.get("repo_deadline") if (
        tier == TIER_SYNTHETIC and plan and units[0]["runner_mode"] == "repair_repo_probe") else None
    limit = window or MAX_DEADLINE_SECONDS
    deadline_seconds = spec.get("deadline_seconds", window or 600)
    if (not isinstance(deadline_seconds, int) or isinstance(deadline_seconds, bool)
            or not MIN_DEADLINE_SECONDS <= deadline_seconds <= limit):
        raise p.DraftError("ASYNC_DEADLINE",
                           "deadline_seconds must be %d-%d"
                           % (MIN_DEADLINE_SECONDS, limit))

    max_launches = spec.get("max_launches", len(units))
    if (not isinstance(max_launches, int) or isinstance(max_launches, bool)
            or not 1 <= max_launches <= len(units)):
        raise p.DraftError(
            "ASYNC_LAUNCH_BUDGET",
            "max_launches must be 1-%d (the number of units)" % len(units))

    expires_text = raw.get("expires_at")
    if expires_text is None:
        expires = moment + timedelta(seconds=deadline_seconds + 60)
        expires_text = p.iso(expires)
    expires = p.parse_iso(expires_text)
    if expires <= moment:
        raise p.DraftError("EXPIRES_AT_PAST", "draft already expired at %s" % p.iso(expires))
    if expires > moment + p.MAX_HORIZON:
        raise p.DraftError("EXPIRES_AT_HORIZON", "expires_at may be at most 7 days ahead")

    idempotency = p._require_str(raw.get("idempotency_key"),
                                 "idempotency_key", 8, 128)
    if not p.IDEMPOTENCY_RE.match(idempotency):
        raise p.DraftError("IDEMPOTENCY_KEY_INVALID",
                           "idempotency_key must be 8-128 characters of [A-Za-z0-9._:-]")

    online_units = units if tier == TIER_ONLINE else []
    capabilities = ["async", "file_write"]
    if online_units:
        capabilities.append("online_model")
    normalized_async = {
        "schema": SCHEMA,
        "execution_tier": tier,
        "parent_job_id": parent,
        "depth": depth,
        "rework_of": rework,
        "deadline_seconds": deadline_seconds,
        "max_launches": max_launches,
        "units": units,
    }
    payload = {
        "task_id": task_id,
        "project_id": project_id,
        "project_identity": project["identity"],
        "draft_schema": DRAFT_SCHEMA,
        "mode": "ASYNC",
        "template": "ASYNC_AGENT",
        "engineering_id": p._engineering_id(project_id, project["identity"]),
        "input_digest": p._digest_files(list(resolved.values())),
        "policy_digest": p.sha256_text(p.canonical_json(normalized_async)),
        "task_key": "",
        "workflow": None,
        "handoff": None,
        "goal": goal,
        "constraints": constraints,
        "allowed_files": list(resolved.values()),
        "expected_artifacts": ["%s/%s" % (unit["unit_id"], item)
                               for unit in units for item in unit["expected_artifacts"]],
        "required_capabilities": capabilities,
        "preferred_worker": "async",
        "budget": {
            "max_model_launches": len(online_units),
            "max_runtime_seconds": min(
                86400, max(1, sum(unit["timeout_seconds"] for unit in units))),
        },
        "expires_at": expires_text,
        "idempotency_key": idempotency,
        "async": normalized_async,
    }
    payload["content_sha256"] = p.sha256_text(p.canonical_json(p.content_of(payload)))
    return payload