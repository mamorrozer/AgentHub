"""Task oracles for CLI_ARTIFACT_WORKER (v0.2.3).

An oracle computes the expected result INDEPENDENTLY, before the model is
called, from the same fictional input data the model receives.  The model never
sees the expected answer, so a match is real evidence rather than an echo.

Only fictional text tasks are supported here.  No production data, no commands,
no file writes outside the run evidence directory.
"""

from __future__ import annotations

import json
import os
import re

from scope import ScopeError, safe_relative, resolve_within, validate_work_root

SUPPORTED_TASK_TYPES = ("temperature_summary",)

REQUIRED_DATA_CLASS = "FICTIONAL_TEXT"


class OracleError(ValueError):
    code = "ORACLE_ERROR"

    def __init__(self, message):
        super().__init__(message)
        self.code = self.__class__.code


class OracleInputError(OracleError):
    code = "ORACLE_INPUT_INVALID"


class OracleScopeError(OracleError):
    code = "ORACLE_SCOPE_INVALID"


class TemperatureSummaryOracle:
    """Extract count / mean / max / min / above-threshold ids from a tiny array."""

    task_type = "temperature_summary"
    threshold_c = 30.0
    decimals = 2

    @staticmethod
    def _label(value):
        number = float(value)
        return str(int(number)) if number.is_integer() else ("%g" % number)

    @staticmethod
    def _id_sort_key(sensor_id):
        """Natural order: S02 < S05 < S10.

        v0.2.4 fix: the specification requires the above-threshold list to be
        in ascending id order, not in the order the rows happened to appear.
        """
        match = re.search(r"(\d+)$", str(sensor_id))
        if match:
            return (0, int(match.group(1)), str(sensor_id))
        return (1, 0, str(sensor_id))

    def spec_text(self, task):
        cfg = task.get("cli_artifact") or {}
        decimals = int(cfg.get("decimals", self.decimals))
        threshold = float(cfg.get("threshold_c", self.threshold_c))
        label = self._label(threshold)
        return (
            "result 必须包含且只包含以下 5 个字段：\n"
            "- count：数据行数（整数）\n"
            "- mean_c：所有温度的算术平均值，保留 %d 位小数（四舍五入）\n"
            "- max_c：最高温度，保留 1 位小数\n"
            "- min_c：最低温度，保留 1 位小数\n"
            "- above_%s：温度严格大于 %s 摄氏度的传感器编号列表，按编号升序，"
            "编号保持原样（字符串）\n" % (decimals, label, label)
        )

    def parse(self, text, task):
        threshold = float((task.get("cli_artifact") or {}).get("threshold_c", self.threshold_c))
        rows = []
        for line_no, raw in enumerate((text or "").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) != 2:
                raise OracleInputError("line %d is not '<id> <temperature>'" % line_no)
            sensor_id, value = parts
            try:
                temp = float(value)
            except ValueError as exc:
                raise OracleInputError("line %d has a non-numeric temperature" % line_no) from exc
            rows.append((sensor_id, temp))
        if not rows:
            raise OracleInputError("temperature array is empty")
        if len(rows) > 200:
            raise OracleInputError("temperature array is too large for this experiment")
        return rows, threshold

    def expected(self, rows, threshold, decimals=2):
        temps = [temp for _, temp in rows]
        mean = round(sum(temps) / len(temps), decimals)
        return {
            "count": len(rows),
            "mean_c": mean,
            "max_c": round(max(temps), 1),
            "min_c": round(min(temps), 1),
            "above_%s" % self._label(threshold): sorted(
                [sid for sid, temp in rows if temp > threshold], key=self._id_sort_key
            ),
        }

    def load(self, task, root, allowed_roots):
        """Return (input_rel, data_text, expected_result, spec_text)."""
        cfg = task.get("cli_artifact")
        if not isinstance(cfg, dict):
            raise OracleScopeError("task must declare a cli_artifact block")
        if str(cfg.get("task_type") or "") != self.task_type:
            raise OracleScopeError("unsupported oracle task_type %r" % cfg.get("task_type"))
        if str(task.get("data_class") or "") != REQUIRED_DATA_CLASS:
            raise OracleScopeError(
                "CLI artifact tasks must declare data_class=%s (fictional text only)"
                % REQUIRED_DATA_CLASS
            )
        try:
            work_dir = validate_work_root(task.get("work_dir"), allowed_roots)
        except ScopeError as exc:
            raise OracleScopeError(str(exc)) from exc
        rel = safe_relative(cfg.get("input_file"), "cli_artifact.input_file")
        path = resolve_within(work_dir, rel, "cli_artifact.input_file")
        if not os.path.isfile(path):
            raise OracleInputError("input file does not exist: %r" % rel)
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        rows, threshold = self.parse(text, task)
        expected = self.expected(
            rows, threshold,
            decimals=int(cfg.get("decimals", self.decimals)),
        )
        return rel, text.strip(), expected, self.spec_text(task)


_ORACLES = {TemperatureSummaryOracle.task_type: TemperatureSummaryOracle()}


def get_oracle(task):
    cfg = task.get("cli_artifact") if isinstance(task, dict) else None
    name = str((cfg or {}).get("task_type") or "")
    oracle = _ORACLES.get(name)
    if oracle is None:
        raise OracleScopeError(
            "no oracle implemented for task_type %r; supported: %s"
            % (name, ", ".join(sorted(_ORACLES)))
        )
    return oracle


def compute_expected(task, root, allowed_roots):
    """Public entry point: independent expectation + prompt data."""
    oracle = get_oracle(task)
    return oracle.load(task, root, allowed_roots)


def write_expected_evidence(path, task_id, run_id, input_rel, expected, spec_text):
    """Persist the oracle answer before the model is called."""
    payload = {
        "schema": "ah-cli-oracle/1",
        "task_id": task_id,
        "run_id": run_id,
        "input_file": input_rel,
        "expected": expected,
        "spec_text": spec_text,
        "computed_before_model_call": True,
        "note": "computed independently from the same fictional input; never sent to the model",
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
    return payload
