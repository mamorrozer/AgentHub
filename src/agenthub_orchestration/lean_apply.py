"""Explicit lead-approved handoff. Never executes commands from a worker or run manifest."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

from agenthub_workers.storage import atomic_write_json, path_lock, read_json
from .lean_check import compact, _decode
from .lean_verify import _run
from .lean_runtime import retest


def review_id(job, proof):
    """Bind both patches, output bytes and frozen project inputs to one review."""
    fields = [job, proof["sha256"], proof["patch_hashes"]]
    if "audit" in proof:
        fields.append(proof["audit"])
    if job.get("coverage_check"):
        fields.append(proof["coverage"])
    if job.get("fix_test"):
        fields.append(proof["differential"])
    raw = json.dumps(fields,
                     sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()[:20]


def _path(root, name):
    if not re.fullmatch(r"(?:[\w.-]+/)*[\w.-]+", name, re.ASCII):
        raise ValueError("invalid project path")
    path = root
    for part in name.split("/"):
        if part.endswith(".") or part.casefold() == ".git" or Path(part).is_reserved():
            raise ValueError("invalid project component")
        path = path / part
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("linked project path")
    if not path.parent.is_dir():
        raise ValueError("missing parent for " + name)
    return path


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _write(path, expected, value):
    if _read(path) != expected:
        raise ValueError("changed during handoff: " + path.name)
    if value is None:
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        staged.write_bytes(value)
        if expected is None:
            # An exclusive link cannot clobber a concurrently created file.
            os.link(staged, path)
        else:
            shutil.copymode(path, staged)
            if _read(path) != expected:
                raise ValueError("changed during staging: " + path.name)
            os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def registration(source, baseline, test):
    """Mirror an existing two-argument test helper, never invent build commands."""
    if not all(isinstance(n,str) and re.fullmatch(r"tests/[A-Za-z_]\w*\.(?:cpp|c)",n,re.ASCII)
               for n in (baseline,test)):
        raise ValueError("--ctest requires named C/C++ test sources")
    old, new = Path(baseline).stem, Path(test).stem
    if old == new or re.search(r"(?<![\w-])"+re.escape(new)+r"(?![\w-])",source,re.I):
        raise ValueError("new CTest target already mentioned")
    matches = list(re.finditer(
        r"(?m)^([ \t]*)([A-Za-z_]\w*)\([ \t]*"+re.escape(old)+r"[ \t]+"+
        re.escape(baseline)+r"[ \t]*\)[ \t]*(\r?\n|$)", source))
    if len(matches)!=1:
        raise ValueError("need one unambiguous CMake test registration")
    match=matches[0]
    indent,helper,ending=match.groups()
    if not re.fullmatch(r"add_\w+_test", helper, re.I):
        raise ValueError("unsupported CMake test helper")
    if not re.search(r"(?im)^[ \t]*(?:function|macro)\([ \t]*"+re.escape(helper)+r"[ \t]", source):
        raise ValueError("test helper must be declared in root CMakeLists.txt")
    line=f"{helper}({new} {test})"
    insert=(("" if ending else "\n")+indent+line+ending)
    return dict(after=old, target=new, insert=line), source[:match.end()]+insert+source[match.end():]


def bind_ctest(spec, root):
    path=root/"CMakeLists.txt"
    if path.is_symlink() or not path.is_file() or path.stat().st_size>256000:
        raise ValueError("missing or oversized CMakeLists.txt")
    source=path.read_bytes().decode("utf8")
    plan,_=registration(source,spec.get("regression"),spec.get("test"))
    return dict(original=source, test=spec["test"]),plan


def _required_tests(text, names):
    # Only count names in complete, zero-failure CTest runs. A log may
    # contain several suites or another framework's successful summary.
    passed = set()
    pending = []
    for line in re.sub(r"\x1b\[[0-9;]*m", "", text).splitlines():
        match = re.fullmatch(
            r"[ \t]*(\d+)/(\d+)\s+Test\s+#(\d+):\s+([\w-]+)\s+\.+\s+Passed\s+[\d.]+\s+sec\s*",line)
        if match:
            pending.append((int(match[1]),int(match[2]),int(match[3]),match[4]))
            continue
        summary = re.fullmatch(r"\s*100% tests passed, 0 tests failed out of (\d+)\s*",line)
        if summary:
            total = int(summary[1])
            if (total == len(pending) and all(row[1]==total and 1<=row[0]<=total for row in pending)
                    and len({r[0] for r in pending})==total and len({r[2] for r in pending})==total):
                passed.update(row[3] for row in pending)
            pending.clear()
    return sorted(set(names)-passed)


def _verify(root, folder, command, timeout, required=()):
    start = time.monotonic()
    with tempfile.NamedTemporaryFile(dir=folder.parent, prefix="check-", suffix=".log", delete=False) as log:
        code, reason = _run(command, root, log, timeout)
    path = Path(log.name)
    raw = path.read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    path.with_suffix(".sha256").write_text(checksum, encoding="ascii")
    text = _decode(raw)
    info = compact(text, code)
    # CTest includes skipped cases in its passed total. Require a clean
    # suite for automatic application if it lists skips or missing tests.
    if info["status"] == "PASS" and re.search(
            r"(?im)^.*(?:\*\*\*Skipped|\*\*\*Not Run|The following tests did not run:)", text):
        info["status"] = "UNVERIFIED"
        info["diagnostics"] = ["CTest reported skipped or unexecuted cases"]
    if required and info["status"] == "PASS":
        missing = _required_tests(text, required)
        if missing:
            info.update(status="UNVERIFIED",diagnostics=["missing passing CTest: "+", ".join(missing)])
    result = {key:info[key] for key in ("status","exit_code","tests","failures","errors","skipped")}
    result.update(log=str(path), sha256=checksum, seconds=round(time.monotonic()-start, 2))
    if required and result["status"] == "PASS":
        result["ctest_passed"] = list(required)
    if reason:
        result["status"] = reason
    if result["status"] != "PASS":
        result["diagnostics"] = info["diagnostics"]
    return result


def handoff(folder, project, reviewed=None, command=(), timeout=600):
    """Preview by default. Never stage, commit or push. Preserve unrelated edits."""
    from .lean_submit import receipt
    root = project.resolve(strict=True)
    lock = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()
    record = folder / ("apply-" + lock[:16] + ".json")
    with path_lock(folder.parent / ("apply-" + lock)), path_lock(folder / "execution"):
        if read_json(folder/"delivery.json")["status"] != "CHECK_EXIT_ZERO":
            raise ValueError("delivery did not pass")
        job = read_json(folder/"request.json")["job"]
        if job.get("managed") or job.get("harness") != "native" or not job.get("baseline_test"):
            raise ValueError("requires native submit with original regression")
        frozen = {**job["inputs"], **job.get("local_files", {})}
        tasks = job["tasks"]
        required = ()
        if job.get("ctest"):
            cmake = job["ctest"]
            if "CMakeLists.txt" in frozen or "CMakeLists.txt" in tasks or cmake["test"] not in tasks:
                raise ValueError("invalid CTest scope")
            frozen["CMakeLists.txt"] = cmake["original"]
            plan, updated = registration(cmake["original"],job["baseline_test"],cmake["test"])
            required = (plan["after"],plan["target"])
        names = sorted(set(frozen) | set(tasks))
        if len(set(n.casefold() for n in names)) != len(names):
            raise ValueError("duplicate paths")
        paths = {n:_path(root, n) for n in names}
        candidate = folder / "candidate"
        if candidate.is_symlink() or candidate.resolve() != candidate:
            raise ValueError("invalid candidate root")
        outputs = {n:_path(candidate, n).read_bytes() for n in tasks}
        report = receipt(folder, read_json(folder/"summary.json"))
        key = report.get("review_id")
        if not key or (reviewed is not None and key != reviewed):
            raise ValueError("missing or stale review id")
        proof = read_json(folder/"module-evidence.json")
        if (review_id(job,proof) != key or
                {n:hashlib.sha256(data).hexdigest() for n,data in outputs.items()} != proof["sha256"]):
            raise ValueError("candidate changed")
        before = {n:frozen[n].encode() if n in frozen else None for n in names}
        after = {**before, **outputs}
        if required:
            after["CMakeLists.txt"] = updated.encode()
        changes = [n for n in names if before[n] != after[n]]
        if not changes:
            raise ValueError("empty change")
        result = dict(run=folder.name, review_id=key, files=changes)
        if required:
            result["ctest"] = plan
        command = retest(job, command)
        command_hash = hashlib.sha256(json.dumps(list(command)).encode()).hexdigest()
        previous = read_json(record,{})
        resuming = previous.get("status") == "PENDING" and previous.get("review_id") == key
        if resuming and reviewed and command_hash != previous.get("command_sha256"):
            raise ValueError("different command for pending project check")
        current = {n:_read(path) for n,path in paths.items()}
        if current == after and previous.get("status") == "APPLIED" and previous.get("review_id") == key:
            if reviewed and command_hash != previous.get("command_sha256"):
                raise ValueError("already applied with a different check, run AH.cmd check separately")
            return dict(result, status="ALREADY_APPLIED", prior_check=previous["check"])
        for n in names:
            if current[n] != before[n] and not (resuming and current[n] == after[n]):
                raise ValueError("project differs from frozen inputs: " + n)
        if reviewed is None:
            return dict(result, status="PENDING" if resuming else "PREVIEW")
        if not command or not 1 <= timeout <= 3600:
            raise ValueError("supply a trusted project test command and bounded timeout")
        result["command_sha256"] = command_hash
        if previous and not resuming:
            # Preserve earlier checks without letting stale approvals match apply-*.json.
            prior = hashlib.sha256(record.read_bytes()).hexdigest()
            atomic_write_json(folder/f"prior-{record.stem}-{prior}.json",previous)
        atomic_write_json(record, dict(result, status="PENDING"))
        written = [n for n in changes if current[n] == after[n]]
        try:
            for n in changes:
                if n not in written:
                    _write(paths[n], before[n], after[n])
                    written.append(n)
            if any(_read(paths[n]) != after[n] for n in names):
                raise ValueError("project drift before checks")
            result["check"] = _verify(root, folder, command, timeout, required)
            if any(_read(_path(root,n)) != after[n] for n in names):
                raise ValueError("project drift during checks")
            if result["check"]["status"] == "PASS":
                result["status"] = "APPLIED"
                atomic_write_json(record, result)
                return result
        except (OSError, ValueError) as exc:
            result["reason"] = str(exc)[:180]
        conflicts = []
        for n in reversed(written):
            try:
                _write(_path(root,n), after[n], before[n])
            except (OSError, ValueError):
                conflicts.append(n)
        result.update(status="CONFLICT" if conflicts else "ROLLED_BACK", conflicts=conflicts)
        atomic_write_json(record, result)
        return result


def main(argv):
    opt = argparse.ArgumentParser(description=__doc__)
    opt.add_argument("run")
    opt.add_argument("--reviewed")
    opt.add_argument("--timeout", type=int, default=600)
    split = argv.index("--") if "--" in argv else len(argv)
    args = opt.parse_args(argv[:split])
    try:
        root = (Path.home()/".agenthub-lean").resolve()
        folder = root/args.run
        if (not re.fullmatch(r"run-[\w-]+", args.run) or folder.resolve() != folder
                or not folder.is_dir()):
            raise ValueError("invalid run")
        if split < len(argv) and args.reviewed is None:
            raise ValueError("supply --reviewed before running project checks")
        row = handoff(folder, Path.cwd(), args.reviewed, argv[split+1:], args.timeout)
        row.pop("command_sha256", None)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        row = dict(status="BLOCKED", reason=str(exc)[:180])
    if os.environ.get("AGENTHUB_LEAN_VIEW") == "lead":
        from .lean_lead import render_apply
        print(render_apply(row))
    else:
        print(json.dumps(row,ensure_ascii=False,separators=(",",":")))
    return 0 if row["status"] in ("PREVIEW","APPLIED","ALREADY_APPLIED") else 2
