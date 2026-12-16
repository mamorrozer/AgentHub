"""Run argv once; retain the byte log locally and send only a bounded summary."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


def _json(row):
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


def _size(row):
    row["summary_chars"] = 0
    while row["summary_chars"] != len(_json(row)):
        row["summary_chars"] = len(_json(row))
    return row


def compact(text: str, code: int) -> dict:
    """Recognize unittest suites or a single pytest summary. Other commands retain exit semantics."""
    clean = re.sub(r"\x1b\[[0-9;]*m", "", text).replace("\r", "")
    tests = None
    skipped = failures = errors = 0
    passed = False
    runs = list(re.finditer(r"(?m)^Ran (\d+) tests? in [\d.]+s\s*$", clean))
    if len(runs) > 1:
        totals = dict(tests=0, skipped=0, failures=0, errors=0)
        statuses = set()
        for i, run in enumerate(runs):
            end = runs[i+1].start() if i+1 < len(runs) else len(clean)
            part = compact(clean[run.start():end], 0)
            for key in totals:
                totals[key] += part[key]
            statuses.add(part["status"])
        tests, skipped = totals["tests"], totals["skipped"]
        failures, errors = totals["failures"], totals["errors"]
        passed = statuses <= {"PASS", "NO_TESTS_RAN"}
    if len(runs) == 1:
        tests = int(runs[0][1])
        result = clean[runs[0].end():].strip().splitlines()
        line = result[0] if result else ""
        counts = dict(re.findall(r"([a-z ]+)=(\d+)", line))
        counts = {k.strip(): int(v) for k, v in counts.items()}
        skipped = counts.get("skipped", 0) + counts.get("expected failures", 0)
        failures = counts.get("failures", 0) + counts.get("unexpected successes", 0)
        errors = counts.get("errors", 0)
        passed = bool(re.fullmatch(r"OK(?: \(.*\))?", line))
    elif not runs:
        matches = re.findall(r"(?m)^=*\s*((?:\d+ (?:passed|failed|skipped|deselected|xfailed|xpassed|errors?|warnings?)(?:, )?)+|no tests ran) in [\d.]+s\b", clean)
        if len(matches) == 1:
            counts = {k: int(v) for v, k in re.findall(r"(\d+) (\w+)", matches[0])}
            skipped = counts.get("skipped", 0) + counts.get("xfailed", 0)
            failures = counts.get("failed", 0)
            errors = counts.get("errors", 0) + counts.get("error", 0)
            tests = counts.get("passed", 0) + counts.get("xpassed", 0) + skipped + failures + errors
            passed = counts.get("passed", 0) > 0

    if code or errors or failures:
        status = "FAILED"
    elif tests is None:
        status = "EXIT_ZERO"
    elif tests <= skipped:
        status = "NO_TESTS_RAN"
    else:
        status = "PASS" if passed else "UNVERIFIED"
    lines = [s.strip() for s in clean.splitlines() if s.strip()]
    important = [s for s in lines if re.search(r"(?i)^(?:fail|error|E +)|\w*error:|: (?:fatal )?error\b", s)]
    diagnostics = []
    if status != "PASS":
        for line in (important[:2] + important[-2:] if important else lines[-3:]):
            if line[:180] not in diagnostics:
                diagnostics.append(line[:180])
    return _size(dict(status=status, exit_code=code, tests=tests, skipped=skipped,
                      failures=failures, errors=errors, diagnostics=diagnostics,
                      raw_chars=len(text)))


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        raise SystemExit("usage: python -m agenthub_orchestration.lean_check -- COMMAND [ARG ...]")
    root = Path.home() / ".agenthub-lean"
    root.mkdir(exist_ok=True)
    start = time.monotonic()
    with tempfile.NamedTemporaryFile(dir=root, prefix="check-", suffix=".log", delete=False) as log:
        try:
            code = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT).returncode
        except OSError as exc:
            log.write(str(exc).encode())
            code = 127
    elapsed = time.monotonic() - start
    raw = Path(log.name).read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("mbcs" if sys.platform == "win32" else "utf-8", "replace")
    row = compact(text, code)
    row.update(log=log.name, seconds=round(elapsed, 3))
    print(_json(_size(row)))
    return code or (1 if row["status"] in ("NO_TESTS_RAN", "UNVERIFIED", "FAILED") else 0)


if __name__ == "__main__":
    raise SystemExit(main())
