"""Bounded candidate checks with durable outcomes and redacted repair hints."""
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from agenthub_workers.storage import atomic_write_json, read_json
from .lean_check import compact, _size


def preflight(job, files):
    """Check host executables without launching processes or inspecting shell text."""
    local = {os.path.normcase(n) for n in [*files, *job.get("inputs", {}), *job.get("local_files", {})]}
    commands = [("primary", job.get("check")), ("compatibility", job.get("compatibility_check")),
                ("matrix", (job.get("worker_acceptance") or {}).get("check"))]
    commands.extend(("project", gate["argv"]) for gate in job.get("local_checks", []))
    for stage, argv in commands:
        if argv is None:
            continue
        if not isinstance(argv,list) or not argv or not isinstance(argv[0],str) or not argv[0]:
            raise ValueError(f"invalid {stage} check command")
        program = argv[0]
        path = Path(program)
        # Relative tools may be part of the candidate or supplied gate files.
        if path.is_absolute():
            available = path.is_file() or shutil.which(program)
        elif os.path.dirname(program) or os.path.normcase(program) in local:
            continue
        else:
            available = shutil.which(program)
        if not available:
            raise RuntimeError(f"{stage} check command unavailable")


def _stop(proc):
    if os.name == "nt":
        try:
            subprocess.run(["taskkill.exe", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


def _run(check, tmp, stream, timeout):
    try:
        proc = subprocess.Popen(check, cwd=tmp, stdin=subprocess.DEVNULL,
                                stdout=stream, stderr=subprocess.STDOUT,
                                start_new_session=os.name != "nt")
    except (OSError, ValueError) as exc:
        stream.write(str(exc).encode("utf8", "replace"))
        return 127, "START_FAILED"
    try:
        return proc.wait(timeout=timeout), None
    except subprocess.TimeoutExpired:
        _stop(proc)
        return 124, "TIMEOUT"


def _diagnose(info, text, hidden, files, *, root=None):
    info = dict(info)
    info["targets"] = []
    if info["status"] in ("PASS", "EXIT_ZERO"):
        if hidden:
            info["diagnostics"] = []
        return _size(info)
    kind = info["status"]
    if kind == "FAILED":
        for category, pattern in (
            ("LINK_ERROR", r"undefined reference|unresolved external|multiple definition"),
            ("INTERFACE_MISMATCH", r"conflicting types|too (?:few|many) arguments|incompatible type"),
            ("COMPILE_ERROR", r":\s*(?:fatal )?error\b|SyntaxError"),
            ("ASSERTION_FAILED", r"assert|mismatch|expected"),
            ("RUNTIME_ERROR", r"exception|traceback|segmentation fault|runtime error"),
        ):
            if re.search(pattern, text, re.I):
                kind = category
                break
    locations = []
    # Permit only configured output names and numeric source lines. Never
    # forward arbitrary excerpts, hidden filenames, stack frames or values.
    normalized = re.sub(r"\x1b\[[0-9;]*m", "", text).replace("\\", "/")
    lines = normalized.splitlines()
    primary = [line for line in lines if re.search(r":\s*(?:fatal )?error\b", line, re.I)]
    # Only outputs in this check's disposable copy can be repair targets.
    known = {n.replace("\\", "/"): n for n in (*hidden, *files)}
    if root is not None:
        base = str(root).replace("\\", "/").rstrip("/")
        prefixes = [base]
        if re.match(r"^[A-Za-z]:/", base):
            prefixes.append("/mnt/" + base[0].lower() + base[2:])
        known.update({prefix + "/" + n.replace("\\", "/"): n
                      for prefix in prefixes for n in files})
    found = {}
    for line in primary or lines:
        match = re.match(r'^\s*(?:File ")?(.+?)(?::|\(|", line )(\d{1,7})\b', line)
        if not match:
            continue
        path, number = match.groups()
        name = known.get(path.removeprefix("./"))
        # Legacy logs lack a copy root. Match the longest known suffix,
        # including private inputs, rather than every basename sibling.
        if root is None and name is None and re.match(r"^(?:[A-Za-z]:)?/", path):
            suffix = max((n for n in known if path.endswith("/" + n)), key=len, default=None)
            name = known.get(suffix)
        if name is not None and name not in hidden:
            found.setdefault(name, number)
    for name in files:
        if name in found:
            info["targets"].append(name)
            locations.append(f"{name}:{found[name]}")
    if hidden:
        info["diagnostics"] = [kind, *locations[:4]]
    return _size(info)


def verify(folder: Path, work: Path, round_id: int, check: list, timeout: float,
           hidden: set, files: list, *, binding=None) -> dict:
    """Run once under the enclosing run lock, or retrieve its terminal result."""
    record = folder / f"verify-{round_id}.json"
    log = folder / f"check-{round_id}.txt"
    if record.exists():
        saved = read_json(record)
        if saved.get("state") != "done":
            raise RuntimeError("uncertain check; inspect work before retry")
        if binding is not None and (saved.get("binding") != binding or not log.is_file()
                or saved.get("log_sha256") != hashlib.sha256(log.read_bytes()).hexdigest()):
            raise RuntimeError("project check binding changed; inspect without replay")
        info = saved["info"]
        if "targets" in info and saved.get("redacted") == bool(hidden):
            return info
        text = log.read_text(encoding="utf8", errors="replace") if log.exists() else ""
        return _diagnose(info, text, hidden, files)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("check timeout must be positive and finite")
    start = time.monotonic()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        shutil.copytree(work, tmp, dirs_exist_ok=True)
        with log.open("wb") as stream:
            atomic_write_json(record, {"state":"started"})
            ready = time.monotonic()
            code, status = _run(check, tmp, stream, timeout)
            checked = time.monotonic()
    raw = log.read_bytes()
    text = raw.decode("utf8", "replace")
    info = compact(text, code)
    if status:
        info["status"] = status
    info = _diagnose(info, text, hidden, files, root=tmp)
    atomic_write_json(record, {"state":"done", "info":info, "redacted":bool(hidden),
                               **({"binding":binding, "log_sha256":hashlib.sha256(raw).hexdigest()}
                                  if binding is not None else {}),
                               "copy_seconds":round(ready-start,4), "check_seconds":round(checked-ready,4)})
    return info


_PROOF_SUITE = """import hashlib, sys, unittest
from pathlib import Path
completed = Path(sys.argv.pop()) if len(sys.argv) > 2 else None
sys.path[:0] = ['src', '.']
class LocatedFailure(unittest.TextTestResult):
    line = None
    source = Path('tests', sys.argv[1]).resolve()
    cases = []
    def record(self, test, status):
        # SubTest.id includes both the parent method and its parameters.
        key = hashlib.sha256(test.id().encode('utf8', 'surrogatepass')).hexdigest()
        self.cases.append(status + key)
    def addSuccess(self, test):
        self.record(test, 'P')
        super().addSuccess(test)
    def addSkip(self, test, reason):
        self.record(test, 'S')
        super().addSkip(test, reason)
    def addExpectedFailure(self, test, err):
        self.record(test, 'S')
        super().addExpectedFailure(test, err)
    def locate(self, err):
        tb = err[2]
        if self.line is None:
            while tb:
                if Path(tb.tb_frame.f_code.co_filename) == self.source:
                    self.line = tb.tb_lineno
                    break  # Show the failing case before entering a shared helper.
                tb = tb.tb_next
    def addFailure(self, test, err):
        self.record(test, 'F')
        self.locate(err)
        super().addFailure(test,err)
    def addSubTest(self, test, subtest, err):
        self.record(subtest, 'P' if err is None else 'F')
        if err is not None and issubclass(err[0],test.failureException):
            self.locate(err)
        super().addSubTest(test,subtest,err)
suite = unittest.TestLoader().discover('tests', pattern=sys.argv[1])
result = unittest.TextTestRunner(resultclass=LocatedFailure).run(suite)
if completed is not None:
    if not result.wasSuccessful() or result.testsRun <= len(result.skipped)+len(result.expectedFailures):
        sys.exit(1)
    print('\\nAH_CASES_V1', *result.cases, flush=True)
    completed.touch()
    sys.exit(0)
if result.testsRun and result.failures and not result.errors and not result.unexpectedSuccesses:
    print('\\nAH_CASES_V1', *result.cases)
    if result.line:
        print('AH_TEST_LINE', result.line)
    print('AH_TEST_ASSERTION')
    sys.exit(42)
sys.exit(0 if result.wasSuccessful() else 1)
"""


def case_protocol(job):
    """The frozen Python command identifies requests predating per-case evidence."""
    return job.get("language") == "python" and "--match-cases-v1" in job["check"][4]


def match_cases(folder, idx):
    """Require an unambiguous green rerun of every red case, including subtests."""
    from collections import Counter
    def load(label):
        path = folder/f"check-{label}.txt"
        if not path.is_file():
            return []
        with path.open("rb") as stream:
            rows = [line.split()[1:] for line in stream if line.startswith(b"AH_CASES_V1 ")]
        if len(rows) != 1 or not all(re.fullmatch(rb"[PFS][a-f0-9]{64}", item) for item in rows[0]):
            return []
        return rows[0]

    red, green = load(f"baseline-{idx}"), load(idx)
    failed = [entry[1:] for entry in red if entry.startswith(b"F")]
    old = Counter(entry[1:] for entry in red)
    new = Counter(entry[1:] for entry in green)
    passed = {entry[1:] for entry in green if entry.startswith(b"P")}
    if not failed or any(old[k] != 1 or new[k] != 1 or k not in passed for k in failed):
        return None
    digest = hashlib.sha256(b"".join(red) + b":" + b"".join(green)).hexdigest()
    return dict(matched=len(failed), sha256=digest)


def fix_command(job):
    """Replay only the new public suite on the immutable original inputs."""
    test = job["fix_test"]
    if job.get("language") == "python":
        if not re.fullmatch(r"tests/[a-zA-Z_]\w*\.py", test, re.ASCII):
            raise ValueError("expected new unittest")
        return [sys.executable, "-I", "-B", "-c", _PROOF_SUITE, Path(test).name]
    original = [n for n in job["inputs"] if n.startswith("src/") and n.endswith(".cpp")]
    sources = job.get("fix_sources", original)
    if (not isinstance(sources, list) or sorted(sources) != sorted(original)
            or not re.fullmatch(r"tests/[\w-]+\.cpp", test, re.ASCII) or
            not all(re.fullmatch(r"src/(?:[\w-]+/)*[\w-]+\.cpp", n, re.ASCII) for n in sources)):
        raise ValueError("invalid fix check paths")
    # Match the project assertion macros. Neither a compiler error nor a
    # process exit (even 42 or SIGABRT) without a located assertion counts.
    marker = r"^\[FAIL\] " + re.escape(test) + r":[1-9][0-9]* expected "
    # Merge inside WSL. Its Windows file handles can otherwise overwrite
    # part of the marker with Bash's SIGABRT diagnostic at a stale offset.
    cmd = ("exec 2>&1; ulimit -c 0; g++ -std=c++17 -Iinclude -Itests -pthread "
           "-Wall -Wextra -Wshadow -Wpedantic -Werror -DNDEBUG "
           + " ".join([*sources, test]) + " -o repro || exit 125; "
           "./repro >repro.log 2>&1; rc=$?; "
           "if [[ $rc == 134 || $rc == 1 ]] && "
           f"hit=$(grep -m1 -Eo '{marker}' repro.log); then "
           "n=${hit##*:}; printf '\\nAH_TEST_LINE %s\\nAH_TEST_ASSERTION\\n' \"${n%% *}\"; exit 42; fi; "
           "if [[ $rc == 0 ]]; then exit 0; fi; exit 1")
    return ["wsl.exe", "--exec", "bash", "-c", cmd]


def mixed_stream_failure(folder, idx):
    """Reject wrapped bytes/text type failures as regression evidence, never echo logs."""
    with (folder / f"check-baseline-{idx}.txt").open("rb") as stream:
        return any(line.startswith(b"TypeError: ") and b"bytes" in line
                   and (b"str" in line or b"string" in line) for line in stream)


def fix_asserted(folder, idx, info):
    if info.get("exit_code") != 42 or info.get("status") != "FAILED":
        return False
    path = folder / f"check-baseline-{idx}.txt"
    return path.is_file() and path.read_bytes().splitlines()[-1:] == [b"AH_TEST_ASSERTION"]


def reported_line(folder, idx):
    """Optional navigation hint from the wrapper, never an acceptance condition."""
    with (folder / f"check-baseline-{idx}.txt").open("rb") as stream:
        stream.seek(max(0,stream.seek(0,os.SEEK_END)-96))
        tail = stream.read().splitlines()
    if len(tail)>=2 and tail[-1] == b"AH_TEST_ASSERTION":
        match = re.fullmatch(rb"AH_TEST_LINE ([1-9][0-9]{0,6})",tail[-2])
        if match:
            return int(match[1])


def coverage_command(spec):
    """For validated C++ submit paths only. Compile the new suite in its own copy."""
    sources = [*spec.get("sources",[]), *(n for n in spec.get("context",[]) if n.endswith(".cpp"))]
    inputs = [*sources,spec["test"]]
    if not all(re.fullmatch(r"(?:src|tests)/(?:[\w-]+/)*[\w-]+\.cpp",n,re.ASCII) for n in inputs):
        raise ValueError("invalid coverage inputs")
    # Keep otherwise unused inline methods in the gcov map, including header-only API.
    # Do not retain source text or arbitrary output from the test in this log.
    cmd = ("set -eo pipefail; export LC_ALL=C; command -v gcov >/dev/null; "
           "g++ -std=c++17 -Iinclude -Itests -pthread -DNDEBUG -O0 --coverage "
           "-fkeep-inline-functions " + " ".join(inputs) + " -o probe; "
           "./probe >/dev/null 2>&1; "
           "gcov -t -r *.gcno | awk -F: '$3==\"Source\" {print \"FILE\",$4; next} "
           "$1 ~ /[0-9#=]/ && $2+0>0 {print $2+0, ($1+0>0)}'")
    return ["wsl.exe","--exec","bash","-c",cmd]


def coverage_result(visible, data, lines):
    """Map only measured executable production lines to nontrivial added/edited lines."""
    import difflib
    changed = set()
    for path, value in data.items():
        if path.startswith("tests/") or value == visible.get(path):
            continue
        old = visible.get(path,"").splitlines()
        new = value.splitlines()
        # Bound diff work for large, repeated machine-generated text.
        if len(old)+len(new) > 10000:
            return dict(status="TOO_LARGE")
        match = difflib.SequenceMatcher(a=old,b=new)
        for op, _, _, start, end in match.get_opcodes():
            if op in ("insert","replace"):
                for pos in range(start,end):
                    text = new[pos].strip()
                    if text and text not in ("{","}","};") and not text.startswith(("//","#")):
                        changed.add((path,pos+1))
    mapped, hit = set(), set()
    executed_files = set()
    current = None
    for line in lines:
        line = line.lstrip("\x00").strip()
        if line.startswith("FILE "):
            current = line[5:].removeprefix("./")
        elif current and re.fullmatch(r"\d{1,8} [01]",line):
            number, executed = line.split()
            location = (current,int(number))
            if executed == "1":
                executed_files.add(current)
            if location in changed:
                mapped.add(location)
                if executed == "1":
                    hit.add(location)
    # Uninstantiated templates can vanish from gcov entirely. Distinguish
    # an empty executable from genuine compile-time checks or tool failure.
    if not mapped and changed and len(executed_files) == 1:
        test = next(iter(executed_files))
        if test.startswith("tests/") and test in data:
            body = re.sub(r"(?m)^[ \t]*#[ \t]*include[ \t]+[<\"][^\n>\"]+[>\"][ \t]*$", "", data[test])
            body = re.sub(r"//[^\n]*|/\*(?s:.*?)\*/", " ", body)
            if re.fullmatch(r"\s*int\s+main\s*\(\s*(?:void\s*)?\)\s*\{\s*(?:return\s+0\s*;\s*)?\}\s*", body):
                return dict(status="MISS", hit=0, measured=0, locations=[test],
                            reason="empty test entry point")
    status = "HIT" if hit else "MISS" if mapped else "NO_LINES"
    result = dict(status=status, hit=len(hit), measured=len(mapped))
    if status == "MISS":
        result["locations"] = [f"{p}:{n}" for p,n in sorted(mapped)[:4]]
    return result
