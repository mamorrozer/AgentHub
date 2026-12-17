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


_CTEST_PROGRESS_HEAD = re.compile(
    r"[ \t]*(\d+)/(\d+)[ \t]+Test[ \t]+#(\d+):[ \t]+")


def _decimal_key(digits):
    """Canonical decimal string: arbitrary length, leading zeros removed."""
    stripped = digits.lstrip("0")
    return stripped if stripped else "0"


def _decimal_leq(left, right):
    return len(left) < len(right) or (
        len(left) == len(right) and left <= right)


def _ctest_skipped_suffix(body, start):
    """Check the strict skipped-progress suffix in linear time without copying."""
    end = len(body)
    while end > start and body[end - 1] in " \t":
        end -= 1
    marker = "***Skipped"
    marker_len = len(marker)
    if end - start >= marker_len and body[end - marker_len:end] == marker:
        return True
    if end - start < 3 or body[end - 3:end] != "sec":
        return False
    before_sec = end - 3
    trim_end = before_sec
    while trim_end > start and body[trim_end - 1] in " \t":
        trim_end -= 1
    if trim_end == before_sec:
        return False
    time_start = trim_end
    while time_start > start and (
            body[time_start - 1].isdigit() or body[time_start - 1] == "."):
        time_start -= 1
    i = time_start
    if i >= trim_end or not body[i].isdigit():
        return False
    while i < trim_end and body[i].isdigit():
        i += 1
    if i < trim_end:
        if body[i] != ".":
            return False
        i += 1
        if i >= trim_end or not body[i].isdigit():
            return False
        while i < trim_end and body[i].isdigit():
            i += 1
        if i != trim_end:
            return False
    if time_start == start or body[time_start - 1] not in " \t":
        return False
    prefix_end = time_start
    while prefix_end > start and body[prefix_end - 1] in " \t":
        prefix_end -= 1
    if prefix_end - start < marker_len:
        return False
    return body[prefix_end - marker_len:prefix_end] == marker


def _ctest_progress(body):
    """Return (seq, total, test_no, skipped) for any CTest progress line."""
    head = _CTEST_PROGRESS_HEAD.match(body)
    if not head:
        return None
    return (_decimal_key(head[1]), _decimal_key(head[2]),
            _decimal_key(head[3]), _ctest_skipped_suffix(body, head.end()))


def _unittest_counts(text):
    """Linear equivalent of findall(r"([a-z ]+)=(\\d+)") over one result line."""
    counts = {}
    i = 0
    n = len(text)
    while i < n:
        char = text[i]
        if "a" <= char <= "z" or char == " ":
            j = i + 1
            while j < n and ("a" <= text[j] <= "z" or text[j] == " "):
                j += 1
            if j < n and text[j] == "=":
                k = j + 1
                while k < n and text[k].isdigit():
                    k += 1
                if k > j + 1:
                    try:
                        value = int(text[j + 1:k])
                    except ValueError:
                        i = k
                        continue
                    counts[text[i:j].strip()] = value
                    i = k
                    continue
            i = j
        else:
            i += 1
    return counts


def _size(row):
    row["summary_chars"] = 0
    while row["summary_chars"] != len(_json(row)):
        row["summary_chars"] = len(_json(row))
    return row


def compact(text: str, code: int) -> dict:
    """Aggregate interleaved unittest, pytest and CTest summaries. Other commands retain exit semantics."""
    clean = re.sub(r"\x1b\[[0-9;]*m", "", text).replace("\r", "")
    tests = skipped = failures = errors = 0
    found = passed = unverified = False
    pending = None
    ctest_progress = {}
    for body in clean.splitlines():
        summary = re.fullmatch(
            r"[ \t]*(\d+)% tests passed, (\d+) tests failed out of (\d+)[ \t]*", body)
        if summary:
            found = True
            failures += int(summary[2])
            total = int(summary[3])
            tests += total
            progress = ctest_progress.get(_decimal_key(summary[3]))
            if progress is not None:
                skipped += min(progress[2], total)
            ctest_progress = {}
            passed |= total > 0
            continue
        if re.fullmatch(r"[ \t]*No tests were found!!![ \t]*", body):
            found = True
            ctest_progress = {}
            continue
        progress = _ctest_progress(body)
        if progress is not None:
            seq, progress_total, test_no, is_skipped = progress
            if (is_skipped and progress_total != "0" and seq != "0"
                    and test_no != "0" and _decimal_leq(seq, progress_total)):
                entry = ctest_progress.get(progress_total)
                if entry is None:
                    entry = [set(), set(), 0]
                    ctest_progress[progress_total] = entry
                if seq not in entry[0] and test_no not in entry[1]:
                    entry[0].add(seq)
                    entry[1].add(test_no)
                    entry[2] += 1
            continue

        summary = re.match(
            r"^=*[ \t]*((?:\d+ (?:passed|failed|skipped|deselected|"
            r"xfailed|xpassed|errors?|warnings?)(?:, )?)+|no tests ran) in [\d.]+s\b", body)
        if summary:
            found = True
            counts = {k: int(v) for v, k in re.findall(r"(\d+) (\w+)", summary[1])}
            seg_skipped = counts.get("skipped", 0) + counts.get("xfailed", 0)
            seg_failures = counts.get("failed", 0)
            seg_errors = counts.get("errors", 0) + counts.get("error", 0)
            skipped += seg_skipped
            failures += seg_failures
            errors += seg_errors
            tests += counts.get("passed", 0) + counts.get("xpassed", 0) + seg_skipped + seg_failures + seg_errors
            passed |= counts.get("passed", 0) > 0
            if counts.get("xpassed") and not counts.get("passed"):
                unverified = True
            continue

        # A unittest run needs its own result even if another runner passed.
        run = re.fullmatch(r"Ran (\d+) tests? in [\d.]+s\s*", body)
        if run:
            found = True
            unverified |= bool(pending)
            pending = int(run[1])
            tests += pending
        elif pending is not None and body.strip():
            result = body.strip()
            counts = _unittest_counts(result)
            seg_skipped = counts.get("skipped", 0) + counts.get("expected failures", 0)
            skipped += seg_skipped
            failures += counts.get("failures", 0) + counts.get("unexpected successes", 0)
            errors += counts.get("errors", 0)
            if pending > seg_skipped:
                if result == "OK" or (
                        result.startswith("OK (") and result.endswith(")")):
                    passed = True
                else:
                    unverified = True
            pending = None

    if not found:
        tests = None
    if pending or unverified:
        passed = False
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
