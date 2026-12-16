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


def review_id(job, proof):
    """Bind both patches, output bytes and frozen project inputs to one review."""
    fields = [job, proof["sha256"], proof["patch_hashes"]]
    if job.get("coverage_check"):
        fields.append(proof["coverage"])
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


def _verify(root, folder, command, timeout):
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
    result = {key:info[key] for key in ("status","exit_code","tests","failures","errors","skipped")}
    result.update(log=str(path), sha256=checksum, seconds=round(time.monotonic()-start, 2))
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
        changes = [n for n in names if before[n] != after[n]]
        if not changes:
            raise ValueError("empty change")
        result = dict(run=folder.name, review_id=key, files=changes)
        command_hash = hashlib.sha256(json.dumps(list(command)).encode()).hexdigest()
        previous = read_json(record,{})
        resuming = previous.get("status") == "PENDING" and previous.get("review_id") == key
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
        atomic_write_json(record, dict(result, status="PENDING"))
        written = [n for n in changes if current[n] == after[n]]
        try:
            for n in changes:
                if n not in written:
                    _write(paths[n], before[n], after[n])
                    written.append(n)
            if any(_read(paths[n]) != after[n] for n in names):
                raise ValueError("project drift before checks")
            result["check"] = _verify(root, folder, command, timeout)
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
    print(json.dumps(row,ensure_ascii=False,separators=(",",":")))
    return 0 if row["status"] in ("PREVIEW","APPLIED","ALREADY_APPLIED") else 2
