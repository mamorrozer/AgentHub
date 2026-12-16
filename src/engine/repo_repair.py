"""Bounded E05 repair stages. No project code is imported or evaluated by Python."""
from difflib import diff_bytes, unified_diff
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile, ZipInfo

import repair_goal as arithmetic
import semantic_repair as semantic
from repair_goal import encode, require


def check(kind, source, tests, module, review=False):
    rows = []
    for path, suite in tests.items():
        if kind == "arithmetic":
            cases = arithmetic.outcomes(source, suite, module,
                                        arithmetic.replay if review else arithmetic.evaluate)
        else:
            cases = semantic.outcomes(source, suite, module, review=review)
        rows.extend(dict(row, test=path) for row in cases)
        require(len(rows) <= 64, "combined module case budget exceeded")
    return rows


def classify(source, tests, module, review):
    try:
        return "arithmetic", check("arithmetic", source, tests, module, review)
    except ValueError:
        return "semantic", check("semantic", source, tests, module, review)


def allowed(kind, source, data, strategy):
    if kind == "arithmetic":
        return data in arithmetic.variants(source, strategy)
    return semantic.allowed(source, data, strategy)


def solve(kind, source, tests, module, strategy):
    solver = arithmetic if kind == "arithmetic" else semantic
    # Only the intersection of all suites can establish a unique repair.
    match = None
    for candidate in solver.variants(source, strategy):
        try:
            rows = check(kind, candidate, tests, module)
        except (SyntaxError, ValueError):
            continue
        if all(row["passed"] for row in rows):
            require(match is None or candidate == match, "ambiguous repair for " + module)
            match = candidate
    return match


def execute(request, root):
    plan = json.loads(request["prompt"].rsplit(" [", 1)[0])
    require(plan["schema"] == "agenthub.repo-repair/1" and request["test_only"], "invalid scope")
    files = {}
    for item in request["inputs"]:
        data = (root / "inputs" / item["path"]).read_bytes()
        require(sha256(data).hexdigest() == item["sha256"], "input drift")
        files[item["path"]] = data
    tests = {}
    for pair in plan["pairs"]:
        path = pair["test"]
        tests.setdefault(pair["source"], {})[path] = files[path]
    owners = plan["assignments"]
    suites = {pair["test"] for pair in plan["pairs"]}
    require(set(tests) == set(owners) and set(files) == set(tests) | suites,
            "incomplete repository snapshot")
    role = request["unit_id"]
    probes = plan["waves"][0]

    def context(name):
        module = name.removeprefix("src/")[:-3].replace("/", ".")
        return files[name], tests[name], module

    if role in probes:
        attempts = {}
        for name, owner in owners.items():
            if role != owner:
                continue
            args = context(name)
            kind, rows = classify(*args, review=False)
            failed = [i for i, row in enumerate(rows) if not row["passed"]]
            result = solve(kind, *args, 1) if failed else None
            attempts[name] = dict(kind=kind, before=rows, failed=failed,
                                  state="UNCHANGED" if not failed else
                                  ("PROPOSED" if result else "SINGLE_EDIT_EXHAUSTED"),
                                  proposed=result.decode() if result else None)
        return {"attempt.json": encode(attempts)}

    def load(rel):
        return json.loads((root / "dependencies" / rel).read_bytes())

    reviewing = role == "certify"
    require(reviewing or role == "replan", "unexpected role")
    decision = load("replan/decision.json") if reviewing else {}
    proposals = {}
    for probe in probes:
        part = load(probe + "/attempt.json")
        require(sorted(part) == sorted(k for k, v in owners.items() if v == probe), "assignment drift")
        proposals.update(part)
    changes, assignments, before, after = {}, {}, {}, {}
    reassigned = []
    for name, attempt in proposals.items():
        args = context(name)
        source, suite, module = args
        kind, rows = classify(*args, review=reviewing)
        failed = [i for i, row in enumerate(rows) if not row["passed"]]
        require(encode([kind, rows, failed]) == encode(
            [attempt["kind"], attempt["before"], attempt["failed"]]), "diagnosis mismatch")
        before[name] = rows
        owner = owners[name]
        data = source
        strategy = 0
        if failed:
            if attempt["proposed"] is not None:
                require(attempt["state"] == "PROPOSED", "missing proposal")
                data = attempt["proposed"].encode()
                strategy = 1
            else:
                require(attempt["state"] == "SINGLE_EDIT_EXHAUSTED", "missing failure evidence")
                reassigned.append(name)
                owner = "replan"
                strategy = 2
                if reviewing:
                    data = decision["changes"][name].encode()
                else:
                    data = solve(kind, *args, strategy)
                    require(data, "no bounded repair after reassignment: " + name)
            require(allowed(kind, source, data, strategy) and data != source, "change outside scope")
            changes[name] = data.decode()
        else:
            require(attempt["state"] == "UNCHANGED" and attempt["proposed"] is None, "unexpected change")
        assignments[name] = dict(initial=owners[name], owner=owner, strategy=strategy,
                                 diagnosis=attempt["state"], failed_cases=failed, family=kind)
        after[name] = check(kind, data, suite, module, review=reviewing)
        require(all(row["passed"] for row in after[name]), "candidate regression: " + name)
    require(changes, "no reproducible failure")
    record = dict(assignments=assignments, changes=changes, reassigned=sorted(reassigned))
    if not reviewing:
        return {"decision.json": encode(record)}
    require(encode(decision) == encode(record), "decision mismatch")
    patch = bytearray()
    for name in sorted(changes):
        data = changes[name].encode()
        for line in diff_bytes(unified_diff, files[name].splitlines(True), data.splitlines(True),
                               ("a/" + name).encode(), ("b/" + name).encode()):
            patch.extend(line)
            if not line.endswith(b"\n"):
                patch.extend(b"\n\\ No newline at end of file\n")
        files[name] = data
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        for path in sorted(files):
            z.writestr(ZipInfo(path), files[path])
    archive = stream.getvalue()
    review = dict(schema="agenthub.repo-review/1", test_only=True, provider_requests=0,
                  inputs=request["inputs"], dependencies=request["dependencies"], plan=plan,
                  cases=sum(map(len, after.values())), before=before, after=after,
                  failed_before=sum(len(v["failed_cases"]) for v in assignments.values()),
                  failed_after=0, changed=sorted(changes), reassigned=sorted(reassigned),
                  assignments=assignments, archive_sha256=sha256(archive).hexdigest(),
                  patch_sha256=sha256(patch).hexdigest())
    return {"candidate.zip": archive, "changes.patch": bytes(patch), "review.json": encode(review)}
