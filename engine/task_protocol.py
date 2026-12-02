"""General low-risk text task protocol (Dispatcher v0.2.4).

v0.2.3 only had one oracle (``temperature_summary``).  v0.2.4 adds a small set
of *general* text task types so the CLI_ARTIFACT_WORKER can serve real
engineering steps instead of a fixed demo:

    requirement_analysis   read-only requirement digest / ambiguity list
    test_case_design       structured test cases from a fictional requirement
    document_review        findings list for a document
    log_analysis           events / anomalies from a fictional log
    code_review            findings list for a read-only code excerpt
    temperature_summary    legacy deterministic oracle (kept for regression)

Everything here treats the model output as UNTRUSTED DATA.  The protocol only
parses, validates, scores objective rules and saves it.  It never executes a
command from the payload and never lets the payload change a budget, a
permission, a model choice or a plan step.

Two levels are deliberately separated:

    ARTIFACT_VALIDATED    schema + objective, machine-checkable rules passed
    REVIEW_REQUIRED       content quality still needs an authorised reviewer
    ACCEPTED              only an explicit authorised acceptance flow may set it

A valid JSON envelope is NEVER reported as a business pass by itself.
"""

from __future__ import annotations

import json
import re

SCHEMA_VERSION = "ah-cli-artifact/1"

# ---------------------------------------------------------------- task types

TASK_TYPES = {
    "test_case_revision": {
        "route_levels": ("L1",),
        "output_schema": "test_case_revision/v1",
        "review_policy": "CONTENT_REVIEW_REQUIRED",
        "description": "有界测试用例字段整改，不重新生成未修改用例",
    },
    "requirement_analysis": {
        "route_levels": ("L0", "L1"),
        "output_schema": "requirement_analysis/v1",
        "review_policy": "STRUCTURE_ONLY",
        "description": "只读需求摘要、验收点与歧义清单",
    },
    "test_case_design": {
        "route_levels": ("L1",),
        "output_schema": "test_case_design/v1",
        "review_policy": "CONTENT_REVIEW_REQUIRED",
        "description": "根据虚构需求生成结构化测试用例（正常/边界/非法）",
    },
    "document_review": {
        "route_levels": ("L1",),
        "output_schema": "document_review/v1",
        "review_policy": "CONTENT_REVIEW_REQUIRED",
        "description": "只读文档审查，输出分级 findings",
    },
    "log_analysis": {
        "route_levels": ("L1",),
        "output_schema": "log_analysis/v1",
        "review_policy": "CONTENT_REVIEW_REQUIRED",
        "description": "只读虚构日志分析，输出事件与异常",
    },
    "code_review": {
        "route_levels": ("L1",),
        "output_schema": "code_review/v1",
        "review_policy": "CONTENT_REVIEW_REQUIRED",
        "description": "只读代码片段审查，输出分级 findings，不产出补丁",
    },
    "test_case_validation": {
        "route_levels": ("L0",),
        "output_schema": "case_validation/v1",
        "review_policy": "STRUCTURE_ONLY",
        "description": "程序校验测试用例编号、字段、覆盖与需求追踪（L0）",
    },
    "temperature_summary": {
        "route_levels": ("L1",),
        "output_schema": "temperature_summary/v1",
        "review_policy": "DETERMINISTIC_ORACLE",
        "description": "旧版确定性温度统计（保留回归，不作为通用任务）",
    },
}

SUPPORTED_TASK_TYPES = tuple(sorted(TASK_TYPES))

# --------------------------------------------------------------- schema specs
# A deliberately small subset: object / array / string / integer / number /
# boolean, with required keys, item schemas, enums, length and range limits.
# This is enough for objective structural validation and avoids a workflow
# framework or a JSON-Schema dependency.

TEST_CASE_SCHEMA = {
    "type": "object",
    "required": ["cases", "ambiguities"],
    "additional_allowed": False,
    "properties": {
        "cases": {
            "type": "array",
            "min_items": 6,
            "max_items": 10,
            "items": {
                "type": "object",
                "required": ["case_id", "title", "category", "requirement_ids",
                             "preconditions", "steps", "expected"],
                "additional_allowed": True,
                "properties": {
                    "case_id": {"type": "string", "pattern": r"^TC-\d{3}$"},
                    "title": {"type": "string", "min_length": 4, "max_length": 120},
                    "category": {"type": "string", "enum": ["normal", "boundary", "invalid"]},
                    "requirement_ids": {
                        "type": "array", "min_items": 1, "max_items": 4,
                        "items": {"type": "string", "pattern": r"^REQ-\d{2}$"},
                    },
                    "preconditions": {"type": "string", "min_length": 2, "max_length": 300},
                    "steps": {
                        "type": "array", "min_items": 2, "max_items": 10,
                        "items": {"type": "string", "min_length": 2, "max_length": 300},
                    },
                    "expected": {"type": "string", "min_length": 2, "max_length": 400},
                },
            },
        },
        "ambiguities": {
            "type": "array",
            "min_items": 0,
            "max_items": 10,
            "items": {
                "type": "object",
                "required": ["requirement_id", "question"],
                "additional_allowed": False,
                "properties": {
                    "requirement_id": {"type": "string", "pattern": r"^REQ-\d{2}$"},
                    "question": {"type": "string", "min_length": 6, "max_length": 300},
                },
            },
        },
    },
}

REQUIREMENT_ANALYSIS_SCHEMA = {
    "type": "object",
    "required": ["requirements", "ambiguities"],
    "additional_allowed": False,
    "properties": {
        "requirements": {
            "type": "array", "min_items": 1, "max_items": 20,
            "items": {
                "type": "object",
                "required": ["requirement_id", "summary", "acceptance"],
                "additional_allowed": False,
                "properties": {
                    "requirement_id": {"type": "string", "pattern": r"^REQ-\d{2}$"},
                    "summary": {"type": "string", "min_length": 4, "max_length": 300},
                    "acceptance": {"type": "string", "min_length": 4, "max_length": 300},
                },
            },
        },
        "ambiguities": {
            "type": "array", "min_items": 0, "max_items": 10,
            "items": {
                "type": "object",
                "required": ["requirement_id", "question"],
                "additional_allowed": False,
                "properties": {
                    "requirement_id": {"type": "string", "pattern": r"^REQ-\d{2}$"},
                    "question": {"type": "string", "min_length": 6, "max_length": 300},
                },
            },
        },
    },
}

DOCUMENT_REVIEW_SCHEMA = {
    "type": "object",
    "required": ["summary", "findings"],
    "additional_allowed": False,
    "properties": {
        "summary": {"type": "string", "min_length": 8, "max_length": 600},
        "findings": {
            "type": "array", "min_items": 0, "max_items": 20,
            "items": {
                "type": "object",
                "required": ["finding_id", "severity", "location", "issue", "suggestion"],
                "additional_allowed": False,
                "properties": {
                    "finding_id": {"type": "string", "pattern": r"^DR-\d{2}$"},
                    "severity": {"type": "string", "enum": ["info", "minor", "major", "blocker"]},
                    "location": {"type": "string", "min_length": 1, "max_length": 120},
                    "issue": {"type": "string", "min_length": 4, "max_length": 300},
                    "suggestion": {"type": "string", "min_length": 4, "max_length": 300},
                },
            },
        },
    },
}

LOG_ANALYSIS_SCHEMA = {
    "type": "object",
    "required": ["summary", "events", "anomalies"],
    "additional_allowed": False,
    "properties": {
        "summary": {"type": "string", "min_length": 8, "max_length": 600},
        "events": {
            "type": "array", "min_items": 1, "max_items": 30,
            "items": {
                "type": "object",
                "required": ["event_id", "level", "message"],
                "additional_allowed": False,
                "properties": {
                    "event_id": {"type": "string", "pattern": r"^EV-\d{2}$"},
                    "level": {"type": "string", "enum": ["info", "warning", "error"]},
                    "message": {"type": "string", "min_length": 4, "max_length": 300},
                },
            },
        },
        "anomalies": {
            "type": "array", "min_items": 0, "max_items": 10,
            "items": {
                "type": "object",
                "required": ["code", "evidence", "impact"],
                "additional_allowed": False,
                "properties": {
                    "code": {"type": "string", "min_length": 3, "max_length": 40},
                    "evidence": {"type": "string", "min_length": 4, "max_length": 300},
                    "impact": {"type": "string", "min_length": 4, "max_length": 300},
                },
            },
        },
    },
}

CODE_REVIEW_SCHEMA = {
    "type": "object",
    "required": ["summary", "findings"],
    "additional_allowed": False,
    "properties": {
        "summary": {"type": "string", "min_length": 8, "max_length": 600},
        "findings": {
            "type": "array", "min_items": 1, "max_items": 20,
            "items": {
                "type": "object",
                "required": ["finding_id", "file", "line", "severity", "issue", "suggestion"],
                "additional_allowed": False,
                "properties": {
                    "finding_id": {"type": "string", "pattern": r"^CR-\d{2}$"},
                    "file": {"type": "string", "min_length": 1, "max_length": 120},
                    "line": {"type": "integer", "minimum": 1, "maximum": 9999},
                    "severity": {"type": "string", "enum": ["info", "minor", "major", "blocker"]},
                    "issue": {"type": "string", "min_length": 4, "max_length": 300},
                    "suggestion": {"type": "string", "min_length": 4, "max_length": 300},
                },
            },
        },
    },
}

SCHEMAS = {
    "test_case_revision/v1": {
        "type": "object", "required": ["case_id", "preconditions", "change_summary"],
        "additional_allowed": False,
        "properties": {
            "case_id": {"type": "string", "enum": ["TC-002"]},
            "preconditions": {"type": "string", "min_length": 8, "max_length": 300},
            "change_summary": {"type": "string", "min_length": 8, "max_length": 500},
        },
    },
    "test_case_design/v1": TEST_CASE_SCHEMA,
    "requirement_analysis/v1": REQUIREMENT_ANALYSIS_SCHEMA,
    "document_review/v1": DOCUMENT_REVIEW_SCHEMA,
    "log_analysis/v1": LOG_ANALYSIS_SCHEMA,
    "code_review/v1": CODE_REVIEW_SCHEMA,
}

# ------------------------------------------------------------- schema checking


class OutputSchemaError(ValueError):
    """The model result does not satisfy the declared output schema."""


def _type_name(value):
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _check_node(node, value, path, errors):
    expected = node.get("type")
    if expected:
        actual = _type_name(value)
        if expected == "number":
            ok = actual in ("number", "integer")
        else:
            ok = actual == expected
        if not ok:
            errors.append("%s: expected %s, got %s" % (path, expected, actual))
            return

    if "enum" in node and value not in node["enum"]:
        errors.append("%s: %r not in %s" % (path, value, node["enum"]))
        return

    if expected == "object":
        if not isinstance(value, dict):
            return
        required = node.get("required") or []
        for key in required:
            if key not in value:
                errors.append("%s.%s: missing required field" % (path, key))
        if node.get("additional_allowed") is False:
            extras = sorted(set(value.keys()) - set(required) - set((node.get("properties") or {}).keys()))
            for key in extras:
                errors.append("%s.%s: unexpected field" % (path, key))
        for key, child in (node.get("properties") or {}).items():
            if key in value:
                _check_node(child, value[key], "%s.%s" % (path, key), errors)
        return

    if expected == "array":
        if not isinstance(value, list):
            return
        if len(value) < int(node.get("min_items", 0)):
            errors.append("%s: %d items < min_items %s" % (path, len(value), node["min_items"]))
        if "max_items" in node and len(value) > int(node["max_items"]):
            errors.append("%s: %d items > max_items %s" % (path, len(value), node["max_items"]))
        child = node.get("items")
        if isinstance(child, dict):
            for index, item in enumerate(value):
                _check_node(child, item, "%s[%d]" % (path, index), errors)
        return

    if expected == "string":
        if not isinstance(value, str):
            return
        if len(value) < int(node.get("min_length", 0)):
            errors.append("%s: length %d < min_length %s" % (path, len(value), node["min_length"]))
        if "max_length" in node and len(value) > int(node["max_length"]):
            errors.append("%s: length %d > max_length %s" % (path, len(value), node["max_length"]))
        pattern = node.get("pattern")
        if pattern and not re.fullmatch(pattern, value):
            errors.append("%s: %r does not match %s" % (path, value, pattern))
        return

    if expected == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return
        if "minimum" in node and value < int(node["minimum"]):
            errors.append("%s: %d < minimum %s" % (path, value, node["minimum"]))
        if "maximum" in node and value > int(node["maximum"]):
            errors.append("%s: %d > maximum %s" % (path, value, node["maximum"]))


def validate_result_schema(schema_name, result):
    """Validate a model ``result`` against a named schema. Raises on failure."""
    schema = SCHEMAS.get(schema_name)
    if schema is None:
        raise OutputSchemaError("unknown output schema %r" % schema_name)
    errors = []
    _check_node(schema, result, "$.result", errors)
    if errors:
        raise OutputSchemaError("; ".join(errors[:12]))
    return True


def validate_output_schema(task_type, declared_schema, result):
    """Check that a step declared the schema belonging to its task type."""
    contract = TASK_TYPES.get(task_type)
    if contract is None:
        raise OutputSchemaError("unsupported task_type %r" % task_type)
    expected = contract["output_schema"]
    if declared_schema != expected:
        raise OutputSchemaError(
            "output_schema %r does not belong to task_type %r (expected %r)"
            % (declared_schema, task_type, expected)
        )
    if expected not in SCHEMAS:
        raise OutputSchemaError("no structural schema registered for %r" % expected)
    return validate_result_schema(expected, result)


def schema_as_text(schema_name):
    """Compact, model-readable description of a schema (no answers)."""
    schema = SCHEMAS[schema_name]
    return (
        "result 必须是一个 JSON 对象，并满足以下结构（键名区分大小写）：\n"
        + json.dumps(schema, ensure_ascii=False, indent=1)
        + "\n上表中的 required 键必须全部出现；enum 只能取列出的值；"
          "pattern 必须完全匹配；min_length/min_items 是下限。"
    )


# --------------------------------------------------------- acceptance checks
# Only objective rules the program can decide.  Content quality is never
# "passed" here; it stays REVIEW_REQUIRED unless an authorised reviewer acts.

def _ids_sequential(values, prefix, digits=3):
    pattern = re.compile(r"^%s-(\d{%d})$" % (prefix, digits))
    numbers = []
    for value in values:
        match = pattern.match(str(value))
        if not match:
            return False, "id %r does not match %s-%s" % (
                value, prefix, "N" * digits)
        numbers.append(int(match.group(1)))
    if not numbers:
        return False, "no ids"
    if sorted(numbers) != list(range(1, len(numbers) + 1)):
        return False, "ids are not contiguous from %s: %s" % (
            "0" * (digits - 1) + "1", sorted(numbers))
    return True, "%d ids contiguous from %s-1" % (len(numbers), prefix)


def _check_case_ids_sequential(result, context):
    cases = result.get("cases") or []
    ids = [str(c.get("case_id")) for c in cases]
    unique = len(ids) == len(set(ids))
    ok, detail = _ids_sequential(ids, "TC")
    if not unique:
        return False, "duplicate case ids: %s" % ids
    return ok, detail


def _check_case_count_range(result, context):
    cases = result.get("cases") or []
    count = len(cases)
    if not 6 <= count <= 10:
        return False, "case count %d is outside 6..10" % count
    return True, "case count %d is within 6..10" % count


def _check_categories_present(result, context):
    categories = {}
    for case in result.get("cases") or []:
        key = str(case.get("category"))
        categories[key] = categories.get(key, 0) + 1
    missing = [name for name in ("normal", "boundary", "invalid")
               if categories.get(name, 0) < 2]
    if missing:
        return False, "categories below minimum 2: %s; counts=%s" % (missing, categories)
    return True, "categories each >=2: %s" % categories


def _check_requirements_traceable(result, context):
    required = set(context.get("requirement_ids") or [])
    if not required:
        return False, "context has no requirement ids to trace"
    covered = set()
    unknown = set()
    for case in result.get("cases") or []:
        for rid in case.get("requirement_ids") or []:
            if rid in required:
                covered.add(rid)
            else:
                unknown.add(rid)
    gaps = sorted(required - covered)
    if unknown:
        return False, "cases reference unknown requirement ids: %s" % sorted(unknown)
    if gaps:
        return False, "uncovered requirements: %s" % gaps
    return True, "all %d requirements covered" % len(required)


def _check_ambiguities_declared(result, context):
    required = list(context.get("ambiguity_ids") or [])
    declared = result.get("ambiguities") or []
    if not isinstance(declared, list):
        return False, "ambiguities is not a list"
    ids = []
    malformed = []
    for item in declared:
        if not isinstance(item, dict):
            malformed.append(repr(item))
            continue
        rid = str(item.get("requirement_id") or "")
        if not rid:
            malformed.append("missing requirement_id")
            continue
        ids.append(rid)
    duplicates = sorted({rid for rid in ids if ids.count(rid) > 1})
    missing = [rid for rid in required if rid not in ids]
    extra = sorted(set(ids) - set(required))
    if malformed or duplicates or missing or extra:
        return False, (
            "ambiguity set must exactly equal the input's marked set; "
            "missing=%s extra=%s duplicates=%s malformed=%s"
            % (missing, extra, duplicates, malformed[:4])
        )
    return True, "ambiguity set exactly %s" % sorted(ids)


def _check_case_steps_nonempty(result, context):
    bad = []
    for case in result.get("cases") or []:
        steps = case.get("steps")
        if not isinstance(steps, list) or len(steps) < 2:
            bad.append(case.get("case_id"))
            continue
        if any(not isinstance(step, str) or len(step.strip()) < 2 for step in steps):
            bad.append(case.get("case_id"))
    if bad:
        return False, "cases with fewer than 2 valid non-empty steps: %s" % bad
    return True, "every case has at least 2 valid non-empty steps"


def _check_findings_sequential(result, context):
    prefix = context.get("finding_prefix") or "DR"
    if result.get("findings") == []:
        return True, "no findings; no synthetic defect required"
    # P1: the document_review schema pins finding ids to two digits
    # ("^DR-\d{2}$"); the sequential check must use the same width.
    return _ids_sequential(
        [f.get("finding_id") for f in (result.get("findings") or [])],
        prefix, digits=2)


def _check_severity_present(result, context):
    severities = {str(f.get("severity")) for f in (result.get("findings") or [])}
    if not severities:
        return result.get("findings") == [], "no findings; severity is not applicable"
    return True, "severities: %s" % sorted(severities)


CHECK_REGISTRY = {
    "test_case_revision": {},
    "test_case_design": {
        "case_count_range": _check_case_count_range,
        "case_ids_sequential": _check_case_ids_sequential,
        "categories_present": _check_categories_present,
        "requirements_traceable": _check_requirements_traceable,
        "ambiguities_declared": _check_ambiguities_declared,
        "case_steps_nonempty": _check_case_steps_nonempty,
    },
    "requirement_analysis": {
        "requirements_traceable": _check_requirements_traceable,
        "ambiguities_declared": _check_ambiguities_declared,
    },
    "document_review": {
        "findings_ids_sequential": _check_findings_sequential,
        "severities_present": _check_severity_present,
    },
    "code_review": {
        "findings_ids_sequential": _check_findings_sequential,
        "severities_present": _check_severity_present,
    },
    "log_analysis": {},
    "temperature_summary": {},
}


KNOWN_CHECKS = {
    "test_case_revision": set(),
    "test_case_design": {
        "case_count_range",
        "case_ids_sequential",
        "categories_present",
        "requirements_traceable",
        "ambiguities_declared",
        "case_steps_nonempty",
    },
    "requirement_analysis": {"requirements_traceable", "ambiguities_declared"},
    "document_review": {"findings_ids_sequential", "severities_present"},
    "code_review": {"findings_ids_sequential", "severities_present"},
    "log_analysis": set(),
    "temperature_summary": set(),
}


def known_checks(task_type):
    return tuple(sorted(KNOWN_CHECKS.get(task_type, {})))


def required_checks(task_type):
    """Checks a plan MUST declare for a task type to be fully enforced."""
    return tuple(sorted(KNOWN_CHECKS.get(task_type, set())))


def run_acceptance_checks(task_type, check_names, result, context):
    """Run declared objective checks. Unknown names are a plan defect."""
    registry = CHECK_REGISTRY.get(task_type)
    if registry is None:
        return [{"name": "task_type_supported", "ok": False,
                "detail": "unsupported task_type %r" % task_type}]
    records = []
    for name in check_names or []:
        func = registry.get(name)
        if func is None:
            records.append({"name": name, "ok": False,
                            "detail": "unknown acceptance check for %r" % task_type})
            continue
        ok, detail = func(result, context or {})
        records.append({"name": name, "ok": bool(ok), "detail": str(detail)})
    return records


def validate_check_declarations(plan_task_type, check_names, require_all=True):
    """Plan validation helper: only known checks may be declared.

    For a CLI step with an objective acceptance registry, ALL registered checks
    must be declared.  A plan cannot silently opt out of a check that the prompt
    claims the program will enforce.  L0 handlers have their own deterministic
    checks, so they only need to reject unknown names.
    """
    declared = set(check_names or [])
    known = set(known_checks(plan_task_type))
    unknown = sorted(declared - known)
    if unknown:
        raise OutputSchemaError(
            "unknown acceptance_checks for %s: %s" % (plan_task_type, unknown)
        )
    if require_all:
        missing = sorted(set(required_checks(plan_task_type)) - declared)
        if missing:
            raise OutputSchemaError(
                "missing mandatory acceptance_checks for %s: %s"
                % (plan_task_type, missing)
            )
    return True


def classify(task_type, schema_ok, checks):
    """Return (artifact_status, verdict, review_required, reason).

    ``ARTIFACT_VALIDATED`` is only structure + objective rules.  It is never
    ``ACCEPTED`` and never a business pass.
    """
    if not schema_ok:
        return "OUTPUT_SCHEMA_INVALID", "CLI_ARTIFACT_FAIL", False, "output schema invalid"
    failed = [c for c in checks if not c.get("ok")]
    if failed:
        return "ARTIFACT_CHECKS_FAILED", "CLI_ARTIFACT_FAIL", False, (
            "objective checks failed: %s"
            % "; ".join("%s: %s" % (c["name"], c.get("detail")) for c in failed[:6])
        )
    policy = (TASK_TYPES.get(task_type) or {}).get("review_policy")
    if policy == "CONTENT_REVIEW_REQUIRED":
        return "ARTIFACT_VALIDATED", "CLI_ARTIFACT_PASS", True, (
            "structure and objective rules passed; content quality still needs review"
        )
    return "ARTIFACT_VALIDATED", "CLI_ARTIFACT_PASS", False, (
        "structure and objective rules passed"
    )


# ------------------------------------------------------------ prompt builder

def build_instruction(task, run_id, input_blocks, schema_text, extra_rules=""):
    """Build a general-task instruction for one controlled CLI step.

    No filesystem paths beyond the declared input names, no plan file, no
    acceptance answer, no command, no budget/permission text from the model.
    ``input_blocks`` is a list of {"path", "sha256", "text"}.
    """
    task_id = str(task["task_id"])
    task_type = str(task.get("task_type"))
    objective = str(task.get("objective") or "")
    blocks = []
    for block in input_blocks:
        blocks.append(
            "--- 输入文件：%s（sha256=%s）---\n%s\n--- 输入结束 ---"
            % (block["path"], block["sha256"], block["text"])
        )
    rules = [
        "必须一次输出一个完整的顶层 JSON 对象：8 个字段全部在同一个对象内，"
        "按 schema_version、task_id、run_id、status、result、artifacts、assumptions、errors "
        "的顺序书写，写完 errors 之后才闭合顶层 }；不得提前闭合顶层对象再追加字段，"
        "不得输出第二个 JSON 对象或分多条消息续写。",
        "只处理上面列出的只读输入，不调用任何工具，不执行任何命令，不读取或写入任何文件。",
        "不得修改预算、权限、模型、任务计划或执行配置。",
        "不得编造输入中不存在的事实；信息不足时写入 ambiguities，而不是猜测。",
        "不要输出 Markdown 代码块标记、解释、寒暄或前后缀。",
    ]
    if extra_rules:
        rules.append(extra_rules)
    if task_type == "test_case_design":
        source_text = "\n".join(str(block.get("text") or "") for block in input_blocks)
        requirement_ids = sorted(set(re.findall(r"REQ-\d{2}", source_text)))
        ambiguity_ids = sorted(set(
            re.findall(r"\[AMBIGUITY\]\s*(REQ-\d{2})", source_text)))
        rules.append("输出 6 到 10 条用例，case_id 从 TC-001 起连续编号且不得重复；"
                     "normal、boundary、invalid 三类各至少 2 条；每条 steps 至少 2 个有效步骤。")
        if requirement_ids:
            rules.append("每条用例的 requirement_ids 只能取以下编号，且每个编号至少被一条用例覆盖：%s。"
                         % "、".join(requirement_ids))
        if ambiguity_ids:
            rules.append("输入中标注为 [AMBIGUITY] 的每个需求，都必须在 ambiguities 中恰好写一条，"
                         "requirement_id 用该需求编号，question 至少 6 个字符；"
                         "不得遗漏、重复或编造输入中不存在的歧义项：%s。"
                         % "、".join(ambiguity_ids))
        else:
            rules.append("输入中没有 [AMBIGUITY] 标注时，ambiguities 必须为空数组；"
                         "不得编造歧义项。")
    return (
        "你是受控的文本任务执行器（不是 AgentHub Worker，也不持有 MCP）。\n"
        "任务类型：%s\n"
        "目标：%s\n"
        "\n"
        "必须只输出一个 JSON 对象，顶层字段必须且只能是：schema_version、task_id、"
        "run_id、status、result、artifacts、assumptions、errors。\n"
        "\n"
        "固定值：\n"
        "- schema_version = %s\n"
        "- task_id = %s\n"
        "- run_id = %s\n"
        "- status = OK\n"
        "- artifacts = []\n"
        "- assumptions = []（必须是数组；如需说明，可在数组内写字符串）\n"
        "- errors = []\n"
        "\n"
        "执行约束：\n"
        "%s\n"
        "\n"
        "%s\n"
        "\n"
        "%s\n"
        "\n"
        "输出前自查：顶层只能有 8 个字段；task_id 与 run_id 必须与上面完全一致；"
        "result 的键名和枚举值必须与结构说明完全一致。\n"
        % (task_type, objective, SCHEMA_VERSION, task_id, run_id,
           "\n".join("- " + rule for rule in rules), schema_text, "\n\n".join(blocks))
    )
