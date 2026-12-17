"""Offline negative checks. Use only local, trusted run archives. No model calls."""
import json
from pathlib import Path
import shutil
import sys
import tempfile

from agenthub_orchestration.lean_apply import handoff


def read(path):
    return json.loads(path.read_bytes())


def verify(rec, archive, folder):
    root = folder / "project"
    root.mkdir()
    clone = shutil.copytree(archive, folder / archive.name)
    job = read(clone / "request.json")["job"]
    proof = read(clone / "module-evidence.json")
    inputs = {**job["inputs"], **job["local_files"]}
    for k, value in inputs.items():
        path = root / k
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(value.encode())
    handoff(clone, root)

    def pristine():
        actual = {x.relative_to(root).as_posix(): x.read_bytes().decode()
                  for x in root.rglob("*") if x.is_file()}
        if actual != inputs:
            raise RuntimeError("project did not return to baseline")

    row = {"run": clone.name, "negative": {}}
    for key in ["candidate/" + n for n in job["tasks"]] + list(proof["audit"]):
        path = clone / key
        initial = path.read_bytes()
        path.write_bytes(initial + b" ")
        try:
            handoff(clone, root)
        except ValueError as exc:
            row["negative"][key] = str(exc)[:80]
        else:
            raise RuntimeError("drift accepted: " + key)
        pristine()
        path.write_bytes(initial)
    result = handoff(clone, root, rec["applied"]["review_id"],
                     [sys.executable, "-I", "-c", "raise SystemExit(9)"])
    if result["status"] != "ROLLED_BACK":
        raise RuntimeError("missing rollback")
    pristine()
    row["forced_failure"] = result["status"]
    return row


if __name__ == "__main__":
    evidence = Path(sys.argv[1])
    rows = []
    for record in read(evidence / "pairs.json") + read(evidence / "extra.json"):
        if "applied" in record:
            original = Path.home() / ".agenthub-lean" / record["run"]
            with tempfile.TemporaryDirectory() as tmp:
                rows.append(verify(record, original, Path(tmp).resolve()))
    if rows != read(evidence / "integrity.json") or not rows:
        raise RuntimeError("evidence mismatch")
    print("Rejected", sum(len(row["negative"]) for row in rows), "changes, rolled back", len(rows))
