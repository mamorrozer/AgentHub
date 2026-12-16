"""Run argv once; retain the byte log locally and send only a bounded summary."""
import hashlib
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
    """Recognize unittest suites or pytest summaries. Other commands retain exit semantics."""
    clean = re.sub(r"\x1b\[[0-9;]*m", "", text).replace("\r", "")
    ctest_found = False
    ctest_tests = ctest_failures = 0
    kept = []
    for line in clean.splitlines(keepends=True):
        body = line.rstrip("\n")
        summary = re.fullmatch(
            r"[ \t]*(\d+)% tests passed, (\d+) tests failed out of (\d+)[ \t]*", body)
        if summary:
            ctest_found = True
            ctest_failures += int(summary.group(2))
            ctest_tests += int(summary.group(3))
        elif re.fullmatch(r"[ \t]*No tests were found!!![ \t]*", body):
            ctest_found = True
        else:
            kept.append(line)
    parse_text = "".join(kept)
    tests = None
    skipped = failures = errors = 0
    passed = False
    unverified = False
    runs = list(re.finditer(r"(?m)^Ran (\d+) tests? in [\d.]+s\s*$", parse_text))
    if len(runs) > 1:
        totals = dict(tests=0, skipped=0, failures=0, errors=0)
        statuses = set()
        for i, run in enumerate(runs):
            end = runs[i+1].start() if i+1 < len(runs) else len(parse_text)
            part = compact(parse_text[run.start():end], 0)
            for key in totals:
                totals[key] += part[key]
            statuses.add(part["status"])
            if part["status"] == "UNVERIFIED":
                unverified = True
        tests, skipped = totals["tests"], totals["skipped"]
        failures, errors = totals["failures"], totals["errors"]
        passed = statuses <= {"PASS", "NO_TESTS_RAN"}
    if len(runs) == 1:
        tests = int(runs[0][1])
        result = parse_text[runs[0].end():].strip().splitlines()
        line = result[0] if result else ""
        counts = dict(re.findall(r"([a-z ]+)=(\d+)", line))
        counts = {k.strip(): int(v) for k, v in counts.items()}
        skipped = counts.get("skipped", 0) + counts.get("expected failures", 0)
        failures = counts.get("failures", 0) + counts.get("unexpected successes", 0)
        errors = counts.get("errors", 0)
        passed = bool(re.fullmatch(r"OK(?: \(.*\))?", line))
        unverified = not passed and tests > skipped
    elif not runs:
        matches = re.findall(r"(?m)^=*\s*((?:\d+ (?:passed|failed|skipped|deselected|xfailed|xpassed|errors?|warnings?)(?:, )?)+|no tests ran) in [\d.]+s\b", parse_text)
        if matches:
            tests = skipped = failures = errors = 0
            for summary in matches:
                counts = {k: int(v) for v, k in re.findall(r"(\d+) (\w+)", summary)}
                seg_skipped = counts.get("skipped", 0) + counts.get("xfailed", 0)
                seg_failures = counts.get("failed", 0)
                seg_errors = counts.get("errors", 0) + counts.get("error", 0)
                skipped += seg_skipped
                failures += seg_failures
                errors += seg_errors
                tests += counts.get("passed", 0) + counts.get("xpassed", 0) + seg_skipped + seg_failures + seg_errors
                passed = passed or counts.get("passed", 0) > 0
            unverified = tests > skipped and not passed and not failures and not errors

    ctest_success = ctest_found and ctest_tests > 0 and ctest_failures == 0
    if ctest_found:
        if tests is None:
            tests = 0
        tests += ctest_tests
        failures += ctest_failures
        if ctest_success and not unverified:
            passed = True

    if code or errors or failures:
        status = "FAILED"
    elif tests is None:
        status = "EXIT_ZERO"
    elif tests <= skipped:
        status = "NO_TESTS_RAN"
    else:
        status = "PASS" if passed else "UNVERIFIED"
    diagnostics = []
    if status != "PASS":
        if tests is None and len(clean) <= 640:
            # Keep short structured payloads, whitespace and repeated rows intact.
            diagnostics = clean.splitlines()
        else:
            lines = list(dict.fromkeys(s.strip() for s in clean.splitlines() if s.strip()))
            important = [s for s in lines if re.search(
                r"(?i)^(?:fail|error|E +|traceback)|error:|: (?:fatal )?error\b|\bfatal:|\bexception\b|错误|失败", s)]
            selected = important[:2] + important[-2:] if important else []
            if tests is None:
                selected = lines[:2] + selected + lines[-2:]
            elif not selected:
                selected = lines[-3:]
            diagnostics = list(dict.fromkeys(
                line if len(line) <= 160 else line[:100] + " ... " + line[-55:]
                for line in selected))
    return _size(dict(status=status, exit_code=code, tests=tests, skipped=skipped,
                      failures=failures, errors=errors, diagnostics=diagnostics,
                      raw_chars=len(text)))


def _decode(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("mbcs" if sys.platform == "win32" else "utf-8", "replace")


def _read_log(root, args):
    """Return 1-based physical lines of an unchanged log emitted by this CLI."""
    if len(args) != 3:
        raise SystemExit("usage: check --read LOG START COUNT")
    path = Path(args[0])
    try:
        start, count = int(args[1]), int(args[2])
        if start < 1 or not 1 <= count <= 100:
            raise ValueError
        if not re.fullmatch(r"check-[a-z0-9_]{8}\.log", path.name):
            raise ValueError
        marker = path.with_suffix(".sha256")
        for f in (path, marker):
            if f.is_symlink() or f.resolve(strict=True).parent != root.resolve() or not f.is_file():
                raise ValueError
        if marker.stat().st_size != 64:
            raise ValueError
        expected = marker.read_text(encoding="ascii")
        digest = hashlib.sha256()
        rows = []
        clipped = False
        used = 0
        number = 1
        with path.open("rb") as stream:
            while chunk := stream.readline(65536):
                digest.update(chunk)
                if start <= number < start + count and number - start == len(rows):
                    value = _decode(chunk.rstrip(b"\r\n"))
                    if used + len(value) <= 4096 or not rows:
                        rows.append(value[:4096])
                        used += len(rows[-1])
                        clipped |= len(value) > 4096
                    else:
                        clipped = True
                number += int(chunk.endswith(b"\n"))
        if digest.hexdigest() != expected:
            raise ValueError
    except (ValueError, OSError, RuntimeError):
        raise SystemExit("invalid or changed log, or invalid range (START >= 1, COUNT 1..100)") from None
    print(_json(dict(start=start, lines=rows, truncated=clipped, sha256=expected)))
    return 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        raise SystemExit("usage: python -m agenthub_orchestration.lean_check -- COMMAND [ARG ...]")
    root = Path.home() / ".agenthub-lean"
    root.mkdir(exist_ok=True)
    if args[0] == "--read":
        return _read_log(root, args[1:])
    start = time.monotonic()
    with tempfile.NamedTemporaryFile(dir=root, prefix="check-", suffix=".log", delete=False) as log:
        try:
            code = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT).returncode
        except OSError as exc:
            log.write(str(exc).encode())
            code = 127
    elapsed = time.monotonic() - start
    raw = Path(log.name).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    with Path(log.name).with_suffix(".sha256").open("x", encoding="ascii") as marker:
        marker.write(digest)
    row = compact(_decode(raw), code)
    row.update(log=log.name, sha256=digest, seconds=round(elapsed, 3))
    print(_json(_size(row)))
    return code or (1 if row["status"] in ("NO_TESTS_RAN", "UNVERIFIED", "FAILED") else 0)


if __name__ == "__main__":
    raise SystemExit(main())
