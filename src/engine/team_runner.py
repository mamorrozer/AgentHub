"""Generic TEST_ONLY team protocol. Only trusted host-provisioned E03 stubs run here.

The candidate and project files are data, never Python modules to import. The
stub is part of the host trust boundary. Process separation is not a sandbox.
"""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import runpy
from zipfile import ZipFile, ZipInfo


class Rejected(ValueError):
    pass


class BusinessMismatch(Rejected):
    def __init__(self, check, expected, actual):
        super().__init__("business mismatch: " + check)
        self.evidence = dict(check=check, expected_sha256=sha256(encode(expected)).hexdigest(),
                             actual_sha256=sha256(encode(actual)).hexdigest())


def require(ok, message):
    if not ok:
        raise Rejected(message)


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf8")


def checked_plan(plan, spec):
    require(isinstance(plan, dict) and set(plan) == {"assignments"}, "expected assignments")
    assignments = plan["assignments"]
    require(isinstance(assignments, dict) and set(assignments) == {"left", "right"},
            "expected two implementation roles")
    claimed = []
    for item in assignments.values():
        require(isinstance(item, dict) and set(item) == {"objective", "paths"}
                and isinstance(item["objective"], str) and item["objective"].strip()
                and len(item["objective"]) <= 2000 and isinstance(item["paths"], list)
                and item["paths"] and all(isinstance(path, str) for path in item["paths"]),
                "invalid work assignment")
        claimed.extend(item["paths"])
    require(len(set(claimed)) == len(claimed) and set(claimed) <= set(spec["outputs"]),
            "conflicting or unexpected write scope")
    if spec["output_policy"] == "all":
        require(sorted(claimed) == spec["outputs"], "incomplete write scope")
    if feedback := spec.get("feedback"):
        old = feedback["paths"]
        require(all(sorted(assignments[a]["paths"]) == old[b]
                    for a, b in (("left", "right"), ("right", "left"))),
                "correction must swap responsibilities within the prior scope")
    return assignments


def checked_edits(edits, assignment, files):
    require(isinstance(edits, dict) and sorted(edits) == sorted(assignment["paths"]),
            "edits differ from assignment")
    for path, text in edits.items():
        require(isinstance(text, str) and text.strip() and "\0" not in text
                and len(text.encode("utf8")) <= 65536 and files.get(path) != text,
                "empty, oversized or unchanged file")
    return edits


def checked_review(review, spec):
    require(isinstance(review, dict) and sorted(review) == spec["checks"], "missing review check")
    for name, item in review.items():
        require(isinstance(item, dict) and set(item) == {"actual", "expected"}
                and item["expected"] not in (None, "", [], {})
                and sha256(encode(item["expected"])).hexdigest() == spec["expected_sha256"][name],
                "check failed: " + name)
    # A malformed later check must not be mistaken for a business rejection.
    mismatches = [name for name, item in review.items()
                  if encode(item["actual"]) != encode(item["expected"])]
    require(len(mismatches) <= 1, "multiple review failures require independent diagnosis")
    if mismatches:
        name = mismatches[0]
        raise BusinessMismatch(name, review[name]["expected"], review[name]["actual"])


def execute(request, root):
    spec = json.loads(request["prompt"])
    role = spec["role"]
    require(role == request["unit_id"] and spec["schema"] == "agenthub.synthetic-team/1"
            and request["test_only"] is True and request["execution_tier"] == "SYNTHETIC",
            "wrong team identity")
    files = {}
    for item in request["inputs"]:
        data = (root / "inputs" / item["path"]).read_bytes()
        require(sha256(data).hexdigest() == item["sha256"], "input changed")
        files[item["path"]] = data.decode("utf8")
    dependencies = {}
    for item in request["dependencies"]:
        data = (root / "dependencies" / item["name"]).read_bytes()
        require(sha256(data).hexdigest() == item["sha256"], "dependency changed")
        dependencies[item["name"]] = json.loads(data)

    def invoke(**extra):
        # The path comes from the supervisor, never from a planner or project file.
        script = Path(request["team_script"])
        data = script.read_bytes()
        require(sha256(data).hexdigest() == spec["script_sha256"], "host agent changed")
        private = root / "approved_role.py"
        with private.open("xb") as handle:
            handle.write(data)
        agent = runpy.run_path(str(private))["run"]
        payload = dict(schema="agenthub.team-context/1", role=role, goal=spec["goal"],
                       files=files, outputs=spec["outputs"], checks=spec["checks"], **extra)
        if spec.get("feedback"):
            payload["feedback"] = spec["feedback"]
        # An in-process mutation of the callback's copy cannot change the review target.
        raw = encode(agent(json.loads(encode(payload))))
        require(len(raw) <= 1024 * 1024, "oversized role response")
        return json.loads(raw)

    if role == "plan":
        plan = invoke()
        checked_plan(plan, spec)
        return {"plan.json": encode(plan)}
    plan = dependencies["plan/plan.json"]
    assignments = checked_plan(plan, spec)
    if role in assignments:
        edits = invoke(assignment=assignments[role])
        return {"edits.json": encode(checked_edits(edits, assignments[role], files))}
    require(role == "review", "unknown role")
    candidate = files.copy()
    for worker, assignment in assignments.items():
        candidate.update(checked_edits(dependencies[worker + "/edits.json"], assignment, files))
    changed = sorted(path for path in candidate if files.get(path) != candidate[path])
    review = invoke(plan=plan, candidate=candidate)
    checked_review(review, spec)
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name in sorted(candidate):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, candidate[name].encode("utf8"))
    archive = stream.getvalue()
    report = dict(schema="agenthub.team-review/1", goal=spec["goal"], test_only=True,
                  inputs=request["inputs"], dependencies=request["dependencies"],
                  roles=spec["roles"], checks=review, changed=changed,
                  expected_sha256=spec["expected_sha256"],
                  manifest_sha256=spec["manifest_sha256"], archive_sha256=sha256(archive).hexdigest(),
                  files={path: sha256(text.encode("utf8")).hexdigest() for path, text in candidate.items()})
    if spec.get("feedback"):
        report["feedback"] = spec["feedback"]
    return {"candidate.zip": archive, "review.json": encode(report)}
