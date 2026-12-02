"""Turn raw build/test/model/review output into structured repair work.

Nothing here executes or edits anything: it only reads evidence text and
produces a :class:`FailureSignal` plus the repair tasks derived from it.

Certainty is the key business distinction:

* ``DETERMINISTIC`` — the evidence is complete and repeatable (a real exit code
  with a parsed failure).  A bounded repair may start.
* ``UNKNOWN``      — the launch or adapter produced no usable outcome (missing
  exit code, denied tool, adapter error).  Reconcile first, never replay.
* ``UNCERTAIN``    — a process started but its terminal state is unknown
  (killed / timed out / lost).  The step must be reconciled by an operator.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, asdict

KIND_COMPILE = "COMPILE_ERROR"
KIND_TEST = "TEST_FAILURE"
KIND_BOUNDARY = "BOUNDARY_MISSING"
KIND_ARTIFACT = "ARTIFACT_MISSING"
KIND_NO_TESTS = "NO_TESTS"
KIND_CLIENT = "CLIENT_ERROR"
KIND_REVIEW = "REVIEW_FINDING"
KIND_NO_CHANGE = "REPAIR_NO_CHANGE"
KIND_INTEGRITY = "TEST_INTEGRITY_VIOLATION"

CERTAINTY_DETERMINISTIC = "DETERMINISTIC"
CERTAINTY_UNKNOWN = "UNKNOWN"
CERTAINTY_UNCERTAIN = "UNCERTAIN"

BOUNDARY_MARKERS = (
    "boundary", "edge_case", "edge case", "off-by-one", "off_by_one",
    "negative", "overflow", "underflow",
    "边界", "负数", "空值", "上限", "下限", "极值", "越界",
)

_RE_FAIL_HEADER = re.compile(r"^(FAIL|ERROR):\s+(\S+)\s+\(([^)]+)\)")
_RE_PYTEST_FAIL = re.compile(r"^FAILED\s+(\S+::\S+)(?:\s+-\s+(.*))?$")
_RE_PYTEST_SUMMARY = re.compile(r"^(\d+) failed")
_RE_RAN = re.compile(r"^Ran\s+(\d+)\s+tests?")
_RE_FILE = re.compile(r'File "([^"]+)", line (\d+)')
_RE_DENIED = re.compile(r"denied_actions")


@dataclass
class FailureSignal:
    kind: str
    certainty: str
    summary: str
    failing_tests: list = field(default_factory=list)
    files: list = field(default_factory=list)
    assertions: list = field(default_factory=list)
    exit_code: int | None = None
    tests_ran: int = 0
    source: str = "TEST_RUN"
    raw_tail: str = ""
    detail: dict = field(default_factory=dict)

    @property
    def signature(self) -> str:
        payload = "|".join([
            self.kind,
            ",".join(sorted(self.failing_tests)),
            ",".join(sorted(self.assertions)),
            ",".join(sorted(self.files)),
        ])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    @property
    def repairable(self) -> bool:
        return self.certainty == CERTAINTY_DETERMINISTIC and self.kind in (
            KIND_COMPILE, KIND_TEST, KIND_BOUNDARY, KIND_ARTIFACT,
            KIND_NO_TESTS, KIND_REVIEW, KIND_NO_CHANGE,
        )

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["signature"] = self.signature
        payload["repairable"] = self.repairable
        return payload

    @classmethod
    def from_dict(cls, payload: dict) -> "FailureSignal":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in payload.items() if k in known})


def _tail(text: str, limit: int = 6000) -> str:
    text = text or ""
    return text[-limit:]


def parse_unittest(text: str) -> dict:
    """Parse the blocked-part of a unittest run (failures/errors/asserts)."""
    lines = (text or "").splitlines()
    cases = []
    ran = 0
    for index, line in enumerate(lines):
        match = _RE_RAN.match(line.strip())
        if match:
            ran = int(match.group(1))
        header = _RE_FAIL_HEADER.match(line.strip())
        if not header:
            continue
        status, method, dotted = header.groups()
        block = []
        for follow in lines[index + 1:index + 40]:
            if follow.startswith(("FAIL:", "ERROR:")) or _RE_RAN.match(follow.strip()):
                break
            if follow.strip():
                block.append(follow.rstrip())
        assertion = ""
        for item in reversed(block):
            stripped = item.strip()
            if stripped.startswith(("AssertionError", "TypeError", "ValueError",
                                    "KeyError", "IndexError", "AttributeError",
                                    "NameError", "ZeroDivisionError", "RuntimeError",
                                    "SyntaxError", "ImportError")):
                assertion = stripped
                break
        files = []
        for item in block:
            for path, lineno in _RE_FILE.findall(item):
                files.append({"path": path, "line": int(lineno)})
        cases.append({
            "test_id": dotted,
            "method": method,
            "status": status,
            "assertion": assertion,
            "frames": files,
        })
    return {"tests_ran": ran, "cases": cases}


def parse_pytest(text: str) -> dict:
    cases = []
    ran = 0
    for line in (text or "").splitlines():
        stripped = line.strip()
        match = _RE_PYTEST_FAIL.match(stripped)
        if match:
            cases.append({"test_id": match.group(1), "method": match.group(1).split("::")[-1],
                          "status": "FAIL", "assertion": (match.group(2) or "").strip(),
                          "frames": []})
        summary = _RE_PYTEST_SUMMARY.match(stripped)
        if summary:
            ran += int(summary.group(1))
    return {"tests_ran": ran, "cases": cases}


def _boundary(cases, raw: str) -> bool:
    """Only the failing cases decide: their own name and assertion text."""
    haystack = " ".join(
        [str(c.get("method") or "") for c in cases] +
        [str(c.get("assertion") or "") for c in cases]
    ).lower()
    return any(marker in haystack for marker in BOUNDARY_MARKERS)


def classify_test_run(returncode, stdout: str, stderr: str, *,
                      compile_only: bool = False) -> FailureSignal | None:
    """Classify a local deterministic run.  ``None`` means the run passed."""
    text = "\n".join(filter(None, [stdout or "", stderr or ""]))
    if returncode == 0:
        return None
    parsed = parse_pytest(text)
    if not parsed["cases"]:
        parsed = parse_unittest(text)
    cases = parsed["cases"]
    files = []
    for case in cases:
        for frame in case.get("frames") or []:
            files.append(frame["path"])
    summary_bits = [c["assertion"] for c in cases if c["assertion"]]

    if compile_only or "SyntaxError" in text or "compileall" in text:
        syntax = re.findall(r"^.*SyntaxError.*$", text, flags=re.MULTILINE)
        return FailureSignal(
            kind=KIND_COMPILE, certainty=CERTAINTY_DETERMINISTIC,
            summary=(syntax[0].strip() if syntax else "compile failed (exit=%s)" % returncode),
            files=sorted(set(files)), assertions=summary_bits[:4],
            exit_code=returncode, source="COMPILE", raw_tail=_tail(text))

    if not cases and parsed["tests_ran"] == 0:
        return FailureSignal(
            kind=KIND_NO_TESTS, certainty=CERTAINTY_DETERMINISTIC,
            summary="no tests were collected (exit=%s)" % returncode,
            exit_code=returncode, source="TEST_RUN", raw_tail=_tail(text))

    kind = KIND_BOUNDARY if _boundary(cases, text) else KIND_TEST
    failing = sorted({c["test_id"] for c in cases})
    return FailureSignal(
        kind=kind, certainty=CERTAINTY_DETERMINISTIC,
        summary="; ".join(summary_bits[:3]) or "%d failing test(s)" % len(failing),
        failing_tests=failing,
        files=sorted({f for f in files if f}),
        assertions=summary_bits[:6],
        exit_code=returncode, tests_ran=int(parsed["tests_ran"] or 0),
        source="TEST_RUN", raw_tail=_tail(text),
        detail={"cases": cases[:20]})


def classify_model_run(*, exit_code, stdout: str, stderr: str, timed_out: bool,
                       killed: bool, diff_files: list, denied_actions: list,
                       status: str | None = None) -> FailureSignal | None:
    """Classify one model repair attempt from its process evidence."""
    text = "\n".join(filter(None, [stdout or "", stderr or ""]))
    if killed or timed_out:
        return FailureSignal(
            kind=KIND_CLIENT, certainty=CERTAINTY_UNCERTAIN,
            summary="model process %s before a terminal outcome" %
                    ("timed out" if timed_out else "was killed"),
            exit_code=None, source="MODEL_RUN", raw_tail=_tail(text))
    if exit_code is None:
        return FailureSignal(
            kind=KIND_CLIENT, certainty=CERTAINTY_UNKNOWN,
            summary="model launch produced no exit code", source="MODEL_RUN",
            raw_tail=_tail(text))
    if exit_code != 0:
        unknown = ("no output produced" in text.lower()
                   or "could not" in text.lower() and "permission" in text.lower())
        return FailureSignal(
            kind=KIND_CLIENT,
            certainty=CERTAINTY_UNKNOWN if unknown else CERTAINTY_DETERMINISTIC,
            summary="model process exit=%s (status=%s)" % (exit_code, status or "UNKNOWN"),
            exit_code=exit_code, source="MODEL_RUN", raw_tail=_tail(text),
            detail={"denied_actions": denied_actions})
    if not diff_files:
        return FailureSignal(
            kind=KIND_NO_CHANGE, certainty=CERTAINTY_DETERMINISTIC,
            summary="model reported success but changed no project file",
            exit_code=0, source="MODEL_RUN", raw_tail=_tail(text),
            detail={"denied_actions": denied_actions, "status": status})
    return None


def classify_review_findings(findings: list) -> FailureSignal | None:
    """Convert reviewer findings (dicts with severity/file/message) to a signal."""
    blocking = [f for f in findings or []
                if str(f.get("severity", "")).upper() in ("HIGH", "CRITICAL", "BLOCKER")]
    if not blocking:
        return None
    return FailureSignal(
        kind=KIND_REVIEW, certainty=CERTAINTY_DETERMINISTIC,
        summary="; ".join(str(f.get("message") or "")[:120] for f in blocking[:3]),
        files=sorted({str(f.get("file") or "") for f in blocking if f.get("file")}),
        assertions=[str(f.get("message") or "") for f in blocking[:6]],
        source="REVIEW", detail={"findings": blocking[:10]})


def _violation_dict(item) -> dict:
    if isinstance(item, dict):
        return item
    text = str(item)
    code, _, detail = text.partition(":")
    return {"code": code.strip(), "detail": detail.strip(), "path": detail.strip()}


def integrity_failure(violations: list) -> FailureSignal:
    normalized = [_violation_dict(v) for v in violations or []]
    return FailureSignal(
        kind=KIND_INTEGRITY, certainty=CERTAINTY_DETERMINISTIC,
        summary="test integrity violation: %s" % "; ".join(
            str(v.get("detail") or v.get("code") or "?") for v in normalized[:3]),
        files=sorted({str(v.get("path") or "") for v in normalized if v.get("path")}),
        source="INTEGRITY", detail={"violations": normalized})


def _src_targets(signal: FailureSignal, project_src: str = "src") -> list:
    files = []
    for path in signal.files:
        normalized = path.replace("\\", "/")
        if "/" + project_src + "/" in normalized or normalized.startswith(project_src + "/"):
            files.append(path)
    return sorted(set(files))


def to_repair_tasks(signal: FailureSignal, *, allow_add_regression_tests: bool,
                    max_new_tests: int, project_src: str = "src",
                    tests_dir: str = "tests") -> list:
    """Structure the failure into explicit repair work items.

    Each task is one bounded node: one bounded model edit, or one local
    verification.  A test file is never a code-repair target.
    """
    tasks = []
    targets = _src_targets(signal, project_src)
    failing = signal.failing_tests
    assertion_text = " | ".join(signal.assertions[:3])

    code_brief = [
        "Repair task: fix the product source so the failing tests pass.",
        "Failure kind: %s." % signal.kind,
        "Failing tests: %s." % (", ".join(failing) or "n/a"),
        "Observed assertion: %s." % (assertion_text or signal.summary),
    ]
    if targets:
        code_brief.append("Files implicated by the traceback: %s." %
                          ", ".join(targets))
    code_brief += [
        "Constraints: edit only files under %s/." % project_src,
        "Do NOT modify, delete, skip or weaken any test file under %s/." % tests_dir,
        "Do NOT special-case the test inputs; fix the underlying behaviour.",
    ]
    tasks.append({
        "task_id": "FIX_CODE",
        "kind": "FIX_CODE",
        "executor": "model",
        "brief": " ".join(code_brief),
        "targets": targets,
        "route_kind": "test_repair",
    })

    needs_test = (
        signal.kind == KIND_BOUNDARY
        and allow_add_regression_tests
        and max_new_tests >= 1
    )
    if needs_test:
        tasks.append({
            "task_id": "ADD_REGRESSION_TEST",
            "kind": "ADD_REGRESSION_TEST",
            "executor": "model",
            "brief": " ".join([
                "Add exactly one new boundary regression test under %s/." % tests_dir,
                "It must pin the boundary case behind: %s." % (assertion_text or signal.summary),
                "The new test must fail on the current (unfixed) source and pass after the fix.",
                "Do not change any existing test method; append a new test only.",
            ]),
            "targets": [],
            "route_kind": "test_authoring",
            "allow_new_file": True,
        })
    return tasks


def root_cause(signal: FailureSignal, history: list) -> dict:
    """Explain a repeated failure from its own recorded history."""
    same = [h for h in history if h.get("signature") == signal.signature]
    unchanged_assertion = len({h.get("summary") for h in same}) <= 1
    return {
        "signature": signal.signature,
        "rounds_with_same_signature": len(same),
        "assertion_stable": unchanged_assertion,
        "observed": signal.summary,
        "files": list(signal.files),
        "explanation": (
            "The same objective failure (%s) survived %d repair round(s); the "
            "assertion text and implicated files did not change, so the repairs "
            "did not reach the real defect." % (signal.kind, len(same))
        ),
        "suggestions": [
            "Review the implicated source file by hand; the model kept editing "
            "the same surface without changing the failing behaviour.",
            "Confirm the requirement behind the assertion; if the test encodes a "
            "different contract than the implementation, that is a human decision, "
            "not an automatic repair.",
            "Provide one concrete failing example (inputs, expected, actual) in the "
            "next brief instead of re-running the same prompt.",
        ],
    }

