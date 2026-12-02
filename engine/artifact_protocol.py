"""Structured CLI artifact protocol (Dispatcher v0.2.3).

The model output is UNTRUSTED DATA.  This module only parses, validates, saves
and compares it.  It never executes a command taken from the payload, never
writes files named by the payload, and never lets the payload change a budget,
a permission, a model choice or another task's state.

Wire format (one JSON object, exactly these top-level keys):

    {
      "schema_version": "ah-cli-artifact/1",
      "task_id": "...",        # must equal the pre-generated execution id
      "run_id": "...",         # must equal the pre-generated execution id
      "status": "OK",          # OK | PARTIAL | FAILED
      "result": {...},         # task-specific, compared with the oracle
      "artifacts": [],         # safe relative names only; never materialised
      "assumptions": [],
      "errors": []
    }

Any extra top-level key is rejected (in particular anything that looks like a
permission/budget/identity override).
"""

from __future__ import annotations

import json
import math
import re

SCHEMA_VERSION = "ah-cli-artifact/1"

REQUIRED_FIELDS = (
    "schema_version",
    "task_id",
    "run_id",
    "status",
    "result",
    "artifacts",
    "assumptions",
    "errors",
)

ALLOWED_STATUSES = ("OK", "PARTIAL", "FAILED")

# Keys that would imply a state change if anything ever applied the payload.
FORBIDDEN_KEYS = frozenset({
    "budget", "max_launches", "timeout_seconds", "permission_mode",
    "permissions", "always_allow", "allowed_tools", "model_id", "effort",
    "agent_id", "claim_epoch", "submission_id", "gateway", "route_level",
    "execution_mode", "next_task", "command", "shell", "argv", "exec",
})

MAX_PAYLOAD_BYTES = 65536
MAX_LIST_ITEMS = 32
MAX_TEXT_CHARS = 4000

# v0.2.4 generic text tasks: the identity/status/result core is mandatory, but
# these metadata arrays are optional and default to empty.  Legacy artifact
# validation stays strict unless the caller explicitly asks for this profile.
OPTIONAL_METADATA_FIELDS = ("artifacts", "assumptions", "errors")

_ABS_PATH_RE = re.compile(r"^(?:/|[A-Za-z]:[\\/]|\\\\)")


class ArtifactProtocolError(ValueError):
    """Base protocol failure with a stable machine-readable code."""

    code = "ARTIFACT_PROTOCOL_ERROR"

    def __init__(self, message):
        super().__init__(message)
        self.code = self.__class__.code


class ArtifactExtractError(ArtifactProtocolError):
    code = "ARTIFACT_NOT_EXTRACTABLE"


class ArtifactSchemaError(ArtifactProtocolError):
    code = "ARTIFACT_SCHEMA_INVALID"


class ArtifactIdMismatchError(ArtifactProtocolError):
    code = "ARTIFACT_ID_MISMATCH"


class ArtifactForbiddenFieldError(ArtifactProtocolError):
    code = "ARTIFACT_FORBIDDEN_FIELD"


class ArtifactComparisonError(ArtifactProtocolError):
    code = "ARTIFACT_MISMATCH"


def _iter_json_objects(text):
    decoder = json.JSONDecoder()
    cursor = 0
    while True:
        start = text.find("{", cursor)
        if start < 0:
            return
        try:
            obj, end = decoder.raw_decode(text[start:])
        except ValueError:
            cursor = start + 1
            continue
        if isinstance(obj, dict):
            yield obj, start, start + end
        cursor = start + max(1, end)


def extract_artifact(text):
    """Return the last JSON object that carries ``schema_version``.

    Accepts a bare object, a fenced ```json block, or text with prose around
    it.  Never evaluates anything: only ``json`` parsing is used.
    """
    if not isinstance(text, str) or not text.strip():
        raise ArtifactExtractError("model output is empty")
    if len(text.encode("utf-8")) > MAX_PAYLOAD_BYTES * 4:
        raise ArtifactExtractError("model output is larger than the protocol allows")

    candidates = list(_iter_json_objects(text))
    if not candidates:
        raise ArtifactExtractError("no JSON object found in model output")
    versioned = [c for c in candidates if "schema_version" in c[0]]
    if not versioned:
        raise ArtifactExtractError("no object carrying schema_version found")
    # Last one wins: models sometimes show the schema first and the answer last.
    return versioned[-1][0]


def _walk_keys(value, path="$"):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key, path
            yield from _walk_keys(item, "%s.%s" % (path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_keys(item, "%s[%d]" % (path, index))


def _check_safe_name(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ArtifactSchemaError("%s must be a non-empty string" % label)
    if len(value) > 200:
        raise ArtifactSchemaError("%s is too long" % label)
    if _ABS_PATH_RE.match(value.strip()):
        raise ArtifactSchemaError("%s must be relative, got %r" % (label, value))
    if ".." in value.replace("\\", "/").split("/"):
        raise ArtifactSchemaError("%s must not traverse: %r" % (label, value))
    return value


def _check_text_list(value, label):
    if not isinstance(value, list):
        raise ArtifactSchemaError("%s must be a list" % label)
    if len(value) > MAX_LIST_ITEMS:
        raise ArtifactSchemaError("%s has too many items" % label)
    for item in value:
        if isinstance(item, str):
            if len(item) > MAX_TEXT_CHARS:
                raise ArtifactSchemaError("%s item is too long" % label)
        elif isinstance(item, dict):
            # errors may be structured {code, summary}
            if set(item.keys()) - {"code", "summary", "field"}:
                raise ArtifactSchemaError("%s object has unsupported keys" % label)
            for key, val in item.items():
                if not isinstance(val, str) or len(val) > MAX_TEXT_CHARS:
                    raise ArtifactSchemaError("%s.%s must be a string" % (label, key))
        else:
            raise ArtifactSchemaError("%s items must be strings or objects" % label)
    return value


def _check_artifacts(value):
    if not isinstance(value, list):
        raise ArtifactSchemaError("artifacts must be a list")
    if len(value) > MAX_LIST_ITEMS:
        raise ArtifactSchemaError("artifacts has too many items")
    for item in value:
        if isinstance(item, str):
            _check_safe_name(item, "artifacts[]")
        elif isinstance(item, dict):
            if set(item.keys()) - {"name", "sha256", "kind"}:
                raise ArtifactSchemaError("artifacts[] object has unsupported keys")
            if "name" not in item:
                raise ArtifactSchemaError("artifacts[] object needs a name")
            _check_safe_name(item.get("name"), "artifacts[].name")
            digest = item.get("sha256")
            if digest is not None and (
                not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            ):
                raise ArtifactSchemaError("artifacts[].sha256 must be 64 hex chars")
        else:
            raise ArtifactSchemaError("artifacts items must be strings or objects")
    return value


def validate_artifact(payload, expected_task_id, expected_run_id):
    """Validate the untrusted payload against pre-generated execution ids.

    Returns a normalised copy.  Raises a specific ``ArtifactProtocolError``
    subclass; the caller records the code and never retries automatically.
    """
    if not isinstance(payload, dict):
        raise ArtifactSchemaError("payload must be a JSON object")

    extras = sorted(set(payload.keys()) - set(REQUIRED_FIELDS))
    if extras:
        raise ArtifactForbiddenFieldError(
            "unexpected top-level field(s): %s" % ", ".join(extras)
        )
    missing = [name for name in REQUIRED_FIELDS if name not in payload]
    if missing:
        raise ArtifactSchemaError("missing required field(s): %s" % ", ".join(missing))

    for key, path in _walk_keys(payload):
        if str(key).lower() in FORBIDDEN_KEYS:
            raise ArtifactForbiddenFieldError(
                "forbidden field %r at %s: model output may not carry state-changing keys"
                % (key, path)
            )

    if str(payload["schema_version"]) != SCHEMA_VERSION:
        raise ArtifactSchemaError(
            "schema_version must be %r, got %r" % (SCHEMA_VERSION, payload["schema_version"])
        )
    if str(payload["task_id"]) != str(expected_task_id):
        raise ArtifactIdMismatchError(
            "task_id mismatch: expected %r got %r" % (expected_task_id, payload["task_id"])
        )
    if str(payload["run_id"]) != str(expected_run_id):
        raise ArtifactIdMismatchError(
            "run_id mismatch: expected %r got %r (a historical result cannot impersonate "
            "this round)" % (expected_run_id, payload["run_id"])
        )

    status = str(payload["status"])
    if status not in ALLOWED_STATUSES:
        raise ArtifactSchemaError(
            "status must be one of %s, got %r" % (", ".join(ALLOWED_STATUSES), status)
        )

    if not isinstance(payload["result"], dict):
        raise ArtifactSchemaError("result must be a JSON object")
    if len(json.dumps(payload["result"], ensure_ascii=False)) > MAX_PAYLOAD_BYTES / 2:
        raise ArtifactSchemaError("result payload is too large")
    _check_artifacts(payload["artifacts"])
    _check_text_list(payload["assumptions"], "assumptions")
    _check_text_list(payload["errors"], "errors")

    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    if len(raw.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ArtifactSchemaError("payload exceeds %d bytes" % MAX_PAYLOAD_BYTES)

    return {
        "schema_version": SCHEMA_VERSION,
        "task_id": str(payload["task_id"]),
        "run_id": str(payload["run_id"]),
        "status": status,
        "result": payload["result"],
        "artifacts": list(payload["artifacts"]),
        "assumptions": list(payload["assumptions"]),
        "errors": list(payload["errors"]),
    }


def validate_generic_artifact(payload, expected_task_id, expected_run_id):
    """Validate a generic text-task envelope and default optional metadata.

    Returns ``(normalised_artifact, defaulted_fields)``.  Only *missing* optional
    arrays are defaulted; a present-but-wrong type is still rejected.  Core
    fields (schema_version/task_id/run_id/status/result) remain mandatory.
    """
    if not isinstance(payload, dict):
        raise ArtifactSchemaError("payload must be a JSON object")
    normalised = dict(payload)
    defaulted = []
    for field in OPTIONAL_METADATA_FIELDS:
        if field not in normalised:
            normalised[field] = []
            defaulted.append(field)
    return validate_artifact(normalised, expected_task_id, expected_run_id), defaulted


def _as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def compare_result(actual, expected, tolerance=1e-6, path="$"):
    """Deep-compare ``actual`` (model) with ``expected`` (independent oracle).

    Numbers may arrive as numeric strings; they are coerced and compared with a
    tolerance.  Any key-set difference, list length difference or non-numeric
    mismatch is a hard failure.  Returns a list of mismatch descriptions.
    """
    mismatches = []
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return ["%s: expected object, got %s" % (path, type(actual).__name__)]
        missing = sorted(set(expected.keys()) - set(actual.keys()))
        extra = sorted(set(actual.keys()) - set(expected.keys()))
        for key in missing:
            mismatches.append("%s.%s: missing" % (path, key))
        for key in extra:
            mismatches.append("%s.%s: unexpected field" % (path, key))
        for key in sorted(set(expected.keys()) & set(actual.keys())):
            mismatches.extend(
                compare_result(actual[key], expected[key], tolerance, "%s.%s" % (path, key))
            )
        return mismatches
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return ["%s: expected list, got %s" % (path, type(actual).__name__)]
        if len(actual) != len(expected):
            mismatches.append("%s: length %d != %d" % (path, len(actual), len(expected)))
        for index, (a_item, e_item) in enumerate(zip(actual, expected)):
            mismatches.extend(
                compare_result(a_item, e_item, tolerance, "%s[%d]" % (path, index))
            )
        return mismatches
    if isinstance(expected, bool):
        return [] if actual is expected else ["%s: %r != %r" % (path, actual, expected)]
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        number = _as_number(actual)
        if number is None:
            mismatches.append("%s: %r is not numeric" % (path, actual))
        elif abs(number - float(expected)) > tolerance:
            mismatches.append("%s: %r != %r" % (path, actual, expected))
        return mismatches
    if actual != expected:
        mismatches.append("%s: %r != %r" % (path, actual, expected))
    return mismatches


def payload_sha256(payload):
    import hashlib

    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_instruction(task_id, run_id, spec_text, data_text):
    """Build the model-facing instruction.  No secrets, no commands, no paths."""
    return (
        "你是受控的文本提取执行器。只处理下面的虚构文本数据，不调用任何工具，"
        "不执行任何命令，不读取或写入任何文件。\n"
        "\n"
        "必须只输出一个 JSON 对象，不要输出解释、寒暄或 Markdown 代码块标记。\n"
        "该 JSON 对象的顶层字段必须且只能是：schema_version、task_id、run_id、"
        "status、result、artifacts、assumptions、errors。\n"
        "\n"
        "固定值：\n"
        "- schema_version = %s\n"
        "- task_id = %s\n"
        "- run_id = %s\n"
        "- status = OK\n"
        "- artifacts = []\n"
        "- assumptions = []（如确有必要可写字符串，但不得改变结果）\n"
        "- errors = []\n"
        "\n"
        "result 必须按下列规范计算：\n"
        "%s\n"
        "\n"
        "数据：\n"
        "%s\n"
        "\n"
        "输出前请自查：task_id 与 run_id 必须与上面完全一致；result 的数字必须是数字，"
        "不得带单位；不得增删 result 字段。\n"
        % (SCHEMA_VERSION, task_id, run_id, spec_text, data_text)
    )
