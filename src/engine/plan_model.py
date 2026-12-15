"""PLAN.md / PLAN.json loading, cross-hashing and validation (v0.2.6).

The plan is intentionally tiny and explicit: no natural-language parser, no
workflow framework.  PLAN.json is the machine-readable contract; PLAN.md is
the human/model-readable objective and acceptance document.  PLAN.json pins
PLAN.md's SHA-256 and both must declare the same plan_id and plan_version.

The fingerprint is the SHA-256 of the canonical PLAN.json payload.  User
authorisations bind to it, so editing the plan invalidates the authorisation
instead of silently widening it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

from scope import ScopeError, safe_relative, resolve_within
from task_protocol import (
    TASK_TYPES,
    SUPPORTED_TASK_TYPES,
    validate_check_declarations,
)

EXECUTION_MODE_LOCAL = "LOCAL_DETERMINISTIC"
EXECUTION_MODE_CLI = "CLI_ARTIFACT_WORKER"
PLAN_EXECUTION_MODES = (EXECUTION_MODE_LOCAL, EXECUTION_MODE_CLI)

ROUTE_LEVELS = ("L0", "L1", "L2", "L3")

LOCAL_HANDLERS = ("requirement_intake", "case_validation", "synthetic_fixture_check")
LOCAL_OUTPUT_SCHEMAS = ("requirement_intake/v1", "case_validation/v1", "synthetic_fixture_check/v1")

_PLAN_ID_RE = re.compile(r"^P-[A-Z0-9][A-Z0-9-]{2,30}$")
_STEP_ID_RE = re.compile(r"^STEP-\d{2}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


class PlanError(ValueError):
    """Plan cannot be loaded or violates the plan contract."""


class PlanVersionConflict(PlanError):
    """The persisted plan state belongs to a different plan revision."""


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def plan_fingerprint(raw):
    """SHA-256 of the canonical PLAN.json payload (no self-referential field)."""
    return sha256_text(canonical_json(raw))


def plan_md_initial_metadata(md_text):
    """Read identity metadata ONLY from the initial key/value block.

    A later ``plan_id:``/``plan_version:`` inside prose is never authoritative.
    Returns a dict; the caller compares it with PLAN.json.
    """
    text = str(md_text).replace("\r\n", "\n").replace("\r", "\n")
    lines = text.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index < len(lines) and re.match(r"^ {0,3}#\s+", lines[index]):
        index += 1
    while index < len(lines) and not lines[index].strip():
        index += 1
    metadata = {}
    while index < len(lines):
        match = re.match(r"^([A-Za-z][A-Za-z0-9_-]*)\s*:\s*(.*)$", lines[index])
        if not match:
            break
        key = match.group(1)
        value = match.group(2).strip()
        if key in metadata:
            raise PlanError("duplicate %s in the initial PLAN.md metadata block" % key)
        metadata[key] = value
        index += 1
    return metadata


def plan_md_semantic_text(md_text):
    """Return PLAN.md contract text with only the version header normalised.

    The initial metadata block's ``plan_version`` is revision metadata.  ALL
    other content, including every line inside ``版本修订``, remains semantic.
    A changelog entry therefore cannot hide a contract change behind a version
    bump; any such text changes the semantic digest and ``revise_plan`` rejects
    it.  Fenced code blocks are opaque Markdown content.
    """
    text = str(md_text).replace("\r\n", "\n").replace("\r", "\n")
    lines = text.splitlines(keepends=True)
    metadata = plan_md_initial_metadata(text)

    # Locate the plan_version row in the same initial block.
    metadata_version_index = None
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index < len(lines) and re.match(r"^ {0,3}#\s+", lines[index]):
        index += 1
    while index < len(lines) and not lines[index].strip():
        index += 1
    while index < len(lines):
        match = re.match(r"^([A-Za-z][A-Za-z0-9_-]*)\s*:\s*.*$", lines[index].rstrip("\n"))
        if not match:
            break
        if match.group(1) == "plan_version" and metadata_version_index is None:
            metadata_version_index = index
        index += 1

    output = []
    fence_char = None
    fence_size = 0
    for line_index, line in enumerate(lines):
        content = line[:-1] if line.endswith("\n") else line
        if fence_char is not None:
            output.append(line)
            close = re.match(
                r"^ {0,3}(%s{%d,})\s*$" % (re.escape(fence_char), fence_size),
                content,
            )
            if close:
                fence_char = None
                fence_size = 0
            continue
        opening = re.match(r"^ {0,3}(`{3,}|~{3,})", content)
        if opening:
            marker = opening.group(1)
            fence_char = marker[0]
            fence_size = len(marker)
            output.append(line)
            continue
        if line_index == metadata_version_index:
            newline = "\n" if line.endswith("\n") else ""
            output.append("plan_version: <VERSION>" + newline)
        else:
            output.append(line)
    return "".join(output)


def plan_md_semantic_fingerprint(md_text):
    """SHA-256 of PLAN.md contract content, excluding revision metadata only."""
    return sha256_text(plan_md_semantic_text(md_text))


class PlanSpec:
    def __init__(self, path, raw, steps, fingerprint, md_sha256, md_semantic_sha256, md_text, base_dir):
        self.path = path
        self.raw = raw
        self.steps = steps
        self.fingerprint = fingerprint
        self.md_sha256 = md_sha256
        self.md_semantic_sha256 = md_semantic_sha256
        self.md_text = md_text
        self.base_dir = base_dir

    @property
    def plan_id(self):
        return self.raw["plan_id"]

    @property
    def version(self):
        return self.raw["plan_version"]

    @property
    def objective(self):
        return self.raw["objective"]

    @property
    def budget(self):
        return self.raw["budget"]

    @property
    def data_class(self):
        return self.raw.get("data_class", "FICTIONAL_TEXT")

    def step_by_id(self, step_id):
        for step in self.steps:
            if step["step_id"] == step_id:
                return step
        return None

    def input_path(self, step, rel):
        return resolve_within(self.base_dir, rel, "input_files[].path")

    def input_hashes(self, step):
        return {item["path"]: item["sha256"] for item in step["input_files"]}


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError) as exc:
        raise PlanError("cannot read plan JSON %r: %s" % (path, exc)) from exc
    if not isinstance(payload, dict):
        raise PlanError("PLAN.json must contain one JSON object")
    return payload


def load_plan(plan_path):
    """Read PLAN.json + PLAN.md and return a PlanSpec (no deep validation)."""
    plan_path = os.path.abspath(plan_path)
    if not os.path.isfile(plan_path):
        raise PlanError("PLAN.json not found: %s" % plan_path)
    raw = _read_json(plan_path)
    base_dir = os.path.dirname(plan_path)

    plan_id = str(raw.get("plan_id") or "")
    version = str(raw.get("plan_version") or "")
    md_rel = raw.get("plan_md") or "PLAN.md"
    if not isinstance(md_rel, str) or not md_rel.strip():
        raise PlanError("plan_md must be a non-empty relative file name")
    try:
        md_rel = safe_relative(md_rel, "plan_md")
    except ScopeError as exc:
        raise PlanError(str(exc)) from exc
    md_path = resolve_within(base_dir, md_rel, "plan_md")
    if not os.path.isfile(md_path):
        raise PlanError("PLAN.md not found: %s" % md_path)
    with open(md_path, "r", encoding="utf-8") as fh:
        md_text = fh.read()
    md_sha256 = sha256_file(md_path)

    declared_md = str(raw.get("plan_md_sha256") or "").lower()
    if declared_md != md_sha256:
        raise PlanError(
            "plan_md_sha256 mismatch: PLAN.json=%r actual=%r (the two plan files "
            "are not the same revision)" % (declared_md, md_sha256)
        )

    steps = raw.get("steps")
    if not isinstance(steps, list) or not steps:
        raise PlanError("PLAN.json must declare a non-empty steps array")

    return PlanSpec(plan_path, raw, steps, plan_fingerprint(raw), md_sha256,
                    plan_md_semantic_fingerprint(md_text), md_text, base_dir)


def _require(condition, message):
    if not condition:
        raise PlanError(message)


def validate_plan(spec):
    """Full structural validation. Returns a list of step ids in DAG order.

    Raises PlanError on the first contract violation.  This function is
    read-only: it never creates state and never launches anything.
    """
    raw = spec.raw
    _require(_PLAN_ID_RE.match(spec.plan_id) is not None,
             "plan_id must match P-... pattern, got %r" % spec.plan_id)
    _require(_VERSION_RE.match(spec.version) is not None,
             "plan_version must look like 1.0.0, got %r" % spec.version)
    _require(isinstance(raw.get("objective"), str) and raw["objective"].strip(),
             "objective must be a non-empty string")
    _require(str(raw.get("data_class") or "") in ("FICTIONAL_TEXT", "SYNTHETIC_TEXT"),
             "data_class must be FICTIONAL_TEXT or SYNTHETIC_TEXT")
    auth = raw.get("acceptance_authority")
    _require(isinstance(auth, list) and auth,
             "acceptance_authority must be a non-empty list")
    _require(all(isinstance(item, str) and item.strip() for item in auth),
             "acceptance_authority entries must be non-empty strings")

    # PLAN.md must declare the same identity in its INITIAL metadata block.
    # A later body line cannot forge plan_id/plan_version.
    try:
        metadata = plan_md_initial_metadata(spec.md_text)
    except PlanError:
        raise
    _require(metadata.get("plan_id") == spec.plan_id,
             "PLAN.md initial metadata must declare plan_id: %s" % spec.plan_id)
    _require(metadata.get("plan_version") == spec.version,
             "PLAN.md initial metadata must declare plan_version: %s" % spec.version)

    budget = raw.get("budget")
    _require(isinstance(budget, dict), "budget must be an object")
    total = budget.get("total_launches")
    _require(isinstance(total, int) and not isinstance(total, bool) and total >= 0,
             "budget.total_launches must be a non-negative integer")
    per_step = budget.get("per_step_max_launches")
    _require(isinstance(per_step, int) and not isinstance(per_step, bool) and per_step >= 1,
             "budget.per_step_max_launches must be a positive integer")
    max_timeout = budget.get("max_timeout_seconds")
    _require(isinstance(max_timeout, int) and max_timeout > 0,
             "budget.max_timeout_seconds must be a positive integer")

    seen_ids = set()
    seqs = set()
    task_ids = set()
    steps_by_id = {}
    projected_launches = 0

    for index, step in enumerate(spec.steps):
        _require(isinstance(step, dict), "steps[%d] must be an object" % index)
        step_id = str(step.get("step_id") or "")
        _require(_STEP_ID_RE.match(step_id) is not None,
                 "steps[%d].step_id must match STEP-NN, got %r" % (index, step_id))
        _require(step_id not in seen_ids, "duplicate step_id %r" % step_id)
        seen_ids.add(step_id)

        seq = step.get("seq")
        _require(isinstance(seq, int) and not isinstance(seq, bool) and seq >= 1,
                 "%s.seq must be a positive integer" % step_id)
        _require(seq not in seqs, "duplicate seq %r" % seq)
        seqs.add(seq)

        task_id = str(step.get("task_id") or "")
        _require(task_id == "%s.%s" % (spec.plan_id, step_id),
                 "%s.task_id must be %s.%s, got %r"
                 % (step_id, spec.plan_id, step_id, task_id))
        _require(task_id not in task_ids, "duplicate task_id %r" % task_id)
        task_ids.add(task_id)

        mode = str(step.get("execution_mode") or "")
        _require(mode in PLAN_EXECUTION_MODES,
                 "%s.execution_mode must be one of %s" % (step_id, PLAN_EXECUTION_MODES))
        route = str(step.get("route_level") or "")
        _require(route in ROUTE_LEVELS, "%s.route_level must be one of %s" % (step_id, ROUTE_LEVELS))

        task_type = str(step.get("task_type") or "")
        _require(task_type in SUPPORTED_TASK_TYPES,
                 "%s.task_type %r is not supported (supported: %s)"
                 % (step_id, task_type, ", ".join(SUPPORTED_TASK_TYPES)))
        allowed_routes = tuple(TASK_TYPES[task_type]["route_levels"])
        _require(route in allowed_routes,
                 "%s: task_type %s does not allow route_level %s (allowed: %s)"
                 % (step_id, task_type, route, ", ".join(allowed_routes)))
        _require(route in ("L0", "L1"),
                 "%s.route_level %s is not executable by this plan runner; "
                 "only L0 and L1 are currently supported" % (step_id, route))
        if route == "L0":
            _require(mode == EXECUTION_MODE_LOCAL,
                     "%s: L0 must use %s" % (step_id, EXECUTION_MODE_LOCAL))
        else:
            _require(mode == EXECUTION_MODE_CLI,
                     "%s: L1 must use %s" % (step_id, EXECUTION_MODE_CLI))

        objective = step.get("objective")
        _require(isinstance(objective, str) and objective.strip(),
                 "%s.objective must be a non-empty string" % step_id)

        inputs = step.get("input_files")
        _require(isinstance(inputs, list), "%s.input_files must be a list" % step_id)
        for pos, item in enumerate(inputs):
            _require(isinstance(item, dict), "%s.input_files[%d] must be an object" % (step_id, pos))
            rel = item.get("path")
            try:
                rel = safe_relative(rel, "%s.input_files[%d].path" % (step_id, pos))
            except ScopeError as exc:
                raise PlanError(str(exc)) from exc
            digest = str(item.get("sha256") or "").lower()
            _require(re.fullmatch(r"[0-9a-f]{64}", digest) is not None,
                     "%s.input_files[%d].sha256 must be 64 hex chars" % (step_id, pos))
            path = spec.input_path(step, rel)
            _require(os.path.isfile(path), "%s input does not exist: %r" % (step_id, rel))
            actual = sha256_file(path)
            _require(actual == digest,
                     "%s input hash mismatch for %r: declared=%s actual=%s"
                     % (step_id, rel, digest, actual))
            item["path"] = rel

        step_budget = step.get("budget")
        _require(isinstance(step_budget, dict), "%s.budget must be an object" % step_id)
        step_launches = step_budget.get("max_launches")
        _require(isinstance(step_launches, int) and not isinstance(step_launches, bool),
                 "%s.budget.max_launches must be an integer" % step_id)
        timeout = step_budget.get("timeout_seconds")
        _require(isinstance(timeout, int) and timeout > 0,
                 "%s.budget.timeout_seconds must be a positive integer" % step_id)
        _require(timeout <= max_timeout,
                 "%s timeout %d exceeds plan cap %d" % (step_id, timeout, max_timeout))

        if mode == EXECUTION_MODE_CLI:
            _require(step_launches >= 1, "%s: CLI step needs max_launches >= 1" % step_id)
            _require(step_launches <= per_step, "%s exceeds per_step_max_launches" % step_id)
            projected_launches += step_launches
            _require(step.get("model_profile"), "%s.model_profile must be declared" % step_id)
        else:
            _require(step_launches == 0,
                     "%s: local deterministic step must not consume model launches" % step_id)

        output_schema = str(step.get("output_schema") or "")
        if mode == EXECUTION_MODE_LOCAL:
            _require(step.get("handler") in LOCAL_HANDLERS,
                     "%s.handler must be one of %s" % (step_id, LOCAL_HANDLERS))
            _require(output_schema in LOCAL_OUTPUT_SCHEMAS,
                     "%s.output_schema must be one of %s" % (step_id, LOCAL_OUTPUT_SCHEMAS))
        else:
            _require(output_schema == TASK_TYPES[task_type]["output_schema"],
                     "%s.output_schema %r does not belong to task_type %s"
                     % (step_id, output_schema, task_type))

        checks = step.get("acceptance_checks")
        _require(isinstance(checks, list), "%s.acceptance_checks must be a list" % step_id)
        try:
            validate_check_declarations(task_type, checks,
                                        require_all=(mode == EXECUTION_MODE_CLI))
        except Exception as exc:
            raise PlanError("%s: %s" % (step_id, exc)) from exc

        deps = step.get("dependencies")
        _require(isinstance(deps, list), "%s.dependencies must be a list" % step_id)
        for dep in deps:
            _require(isinstance(dep, str) and _STEP_ID_RE.match(dep) is not None,
                     "%s.dependencies contains an invalid id %r" % (step_id, dep))
            _require(dep != step_id, "%s cannot depend on itself" % step_id)

        validation_deps = step.get("validation_dependencies", [])
        _require(isinstance(validation_deps, list) and all(isinstance(dep, str) for dep in validation_deps)
                 and len(validation_deps) == len(set(validation_deps)),
                 "%s.validation_dependencies must be a unique list" % step_id)
        _require(all(dep in deps for dep in validation_deps),
                 "%s.validation_dependencies must be declared dependencies" % step_id)
        if validation_deps:
            _require(mode == EXECUTION_MODE_LOCAL and step.get("handler") == "case_validation",
                     "%s validation dependencies require the fixed L0 case validator" % step_id)

        escalation = step.get("escalation_conditions")
        _require(isinstance(escalation, list),
                 "%s.escalation_conditions must be a list" % step_id)

        steps_by_id[step_id] = step

    for step_id, step in steps_by_id.items():
        for dep in step["dependencies"]:
            _require(dep in steps_by_id,
                     "%s depends on unknown step %r" % (step_id, dep))

    _require(projected_launches <= total,
             "projected model launches %d exceed plan budget.total_launches %d"
             % (projected_launches, total))

    order = topological_order(spec)
    _require(len(order) == len(spec.steps), "plan graph is not a single DAG")
    return order


def topological_order(spec):
    """Kahn topological sort; ties broken by seq. Raises on a cycle."""
    steps = {step["step_id"]: step for step in spec.steps}
    indegree = {sid: 0 for sid in steps}
    children = {sid: [] for sid in steps}
    for sid, step in steps.items():
        for dep in step.get("dependencies") or []:
            if dep not in steps:
                raise PlanError("%s depends on unknown step %r" % (sid, dep))
            indegree[sid] += 1
            children[dep].append(sid)

    ready = sorted([sid for sid, degree in indegree.items() if degree == 0],
                   key=lambda sid: steps[sid]["seq"])
    order = []
    while ready:
        sid = ready.pop(0)
        order.append(sid)
        for child in children[sid]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
        ready.sort(key=lambda item: steps[item]["seq"])

    if len(order) != len(steps):
        unresolved = sorted(set(steps) - set(order))
        raise PlanError("dependency cycle detected among: %s" % unresolved)
    return order


def dependency_closure(spec, step_id):
    """All transitive prerequisites of one step (used for blocking messages)."""
    steps = {step["step_id"]: step for step in spec.steps}
    out, stack = set(), [step_id]
    while stack:
        current = stack.pop()
        for dep in steps[current].get("dependencies") or []:
            if dep not in out:
                out.add(dep)
                stack.append(dep)
    return sorted(out)
