"""Offline E05 arithmetic repair. No imports, execution or edits of project modules."""
from __future__ import annotations

import ast
from difflib import diff_bytes, unified_diff
from hashlib import sha256
from io import BytesIO
from itertools import combinations, product
import json
import operator
from pathlib import Path
import tokenize
from zipfile import ZipFile, ZipInfo


OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
TOKENS = ("+", "-", "*", "//", "%")
LIMIT = 10**9


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def integer(node):
    sign = 1
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        node = node.operand
        sign = -1
    require(isinstance(node, ast.Constant) and type(node.value) is int
            and abs(node.value) <= LIMIT, "expected a bounded integer")
    return sign * node.value


def parse_function(source):
    require(tokenize.detect_encoding(BytesIO(source).readline)[0] == "utf-8", "UTF-8 required")
    body = ast.parse(source.decode("utf8")).body
    require(len(body) == 1 and isinstance(body[0], ast.FunctionDef), "one function required")
    fn = body[0]
    args = fn.args
    require(not (fn.decorator_list or fn.returns or getattr(fn, "type_params", [])
                 or args.defaults or args.posonlyargs or args.vararg or args.kwarg
                 or args.kwonlyargs or any(a.annotation for a in args.args)),
            "plain positional function required")
    names = [a.arg for a in args.args]
    require(1 <= len(names) <= 6 and len(set(names)) == len(names), "invalid arguments")
    require(len(fn.body) == 1 and isinstance(fn.body[0], ast.Return), "one return required")
    expr = fn.body[0].value
    require(expr is not None and expr.lineno == expr.end_lineno, "single line expression required")
    require(sum(1 for _ in ast.walk(expr)) <= 40, "expression too large")
    for node in ast.walk(expr):
        if isinstance(node, ast.BinOp):
            require(type(node.op) in OPS, "unsupported operator")
        elif isinstance(node, ast.Name):
            require(node.id in names, "unbound name")
        elif isinstance(node, (ast.Constant, ast.UnaryOp)):
            integer(node)
        else:
            require(type(node) in OPS or isinstance(node, (ast.Load, ast.USub)), "unsupported syntax")
    compile(source, "<module>", "exec", dont_inherit=True)
    return fn.name, names, expr


def assertions(data, module, function, arity):
    require(tokenize.detect_encoding(BytesIO(data).readline)[0] == "utf-8", "UTF-8 required")
    compile(data, "<tests>", "exec", dont_inherit=True)
    body = ast.parse(data.decode("utf8")).body
    require(len(body) > 1 and isinstance(body[0], ast.ImportFrom), "missing test import")
    imp = body[0]
    require(not imp.level and imp.module == module and len(imp.names) == 1
            and imp.names[0].name == function and not imp.names[0].asname, "wrong test import")
    cases = []
    seen = set()
    for item in body[1:]:
        if isinstance(item, ast.FunctionDef):
            require(item.name.startswith("test_") and item.name not in seen
                    and not (item.decorator_list or item.returns or item.args.args
                             or item.args.kwonlyargs or item.args.vararg or item.args.kwarg
                             or item.args.posonlyargs or getattr(item, "type_params", [])),
                    "unsupported test function")
            seen.add(item.name)
            statements = item.body
        else:
            statements = [item]
        for stmt in statements:
            require(isinstance(stmt, ast.Assert) and not stmt.msg, "only bare assertions supported")
            test = stmt.test
            require(isinstance(test, ast.Compare) and len(test.ops) == 1
                    and isinstance(test.ops[0], ast.Eq), "expected equality")
            call = test.left
            require(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id == function and not call.keywords
                    and len(call.args) == arity, "unexpected invocation")
            cases.append(([integer(arg) for arg in call.args], integer(test.comparators[0])))
    require(2 <= len(cases) <= 64 and len({tuple(args) for args, _ in cases}) >= 2,
            "need two distinct inputs and at most 64 cases")
    return cases


def evaluate(node, env):
    if isinstance(node, ast.BinOp):
        return OPS[type(node.op)](evaluate(node.left, env), evaluate(node.right, env))
    return env[node.id] if isinstance(node, ast.Name) else integer(node)


def replay(node, env):
    """Independent stack evaluator for the review process."""
    stack = []
    pending = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, ast.BinOp):
            pending.extend([current.op, current.right, current.left])
        elif isinstance(current, ast.Name):
            stack.append(env[current.id])
        elif isinstance(current, (ast.Constant, ast.UnaryOp)):
            stack.append(integer(current))
        else:
            b, a = stack.pop(), stack.pop()
            if isinstance(current, ast.Add):
                stack.append(a + b)
            elif isinstance(current, ast.Sub):
                stack.append(a - b)
            elif isinstance(current, ast.Mult):
                stack.append(a * b)
            elif isinstance(current, ast.FloorDiv):
                stack.append(a // b)
            elif isinstance(current, ast.Mod):
                stack.append(a % b)
            else:
                raise ValueError("unknown operation")
    require(len(stack) == 1, "invalid expression")
    return stack[0]


def outcomes(source, tests, module, evaluator=evaluate):
    function, names, expression = parse_function(source)
    results = []
    for args, expected in assertions(tests, module, function, len(names)):
        try:
            value = evaluator(expression, dict(zip(names, args)))
        except ZeroDivisionError:
            value = "ZeroDivisionError"
        results.append(dict(args=args, expected=expected, actual=value, passed=value == expected))
    return results


def variants(source, edits):
    """Enumerate only bounded operator substitutions, preserving all other bytes."""
    lines = source.splitlines(keepends=True)
    tokens = [t for t in tokenize.tokenize(BytesIO(source).readline)
              if t.type == tokenize.OP and t.string in TOKENS]
    require(len(tokens) <= 8, "mutation budget exceeded")
    for group in combinations(tokens, edits):
        choices = [[op for op in TOKENS if op != t.string] for t in group]
        for replacement in product(*choices):
            changed = lines.copy()
            for t, op in reversed(list(zip(group, replacement))):
                index = t.start[0] - 1
                text = changed[index].decode("utf8")
                changed[index] = (text[:t.start[1]] + op + text[t.end[1]:]).encode("utf8")
            yield b"".join(changed)


def propose(source, tests, module, edits):
    matches = set()
    for candidate in variants(source, edits):
        try:
            results = outcomes(candidate, tests, module)
        except (SyntaxError, ValueError):
            continue
        if all(row["passed"] for row in results):
            matches.add(candidate)
            require(len(matches) == 1, "ambiguous repair for " + module)
    return next(iter(matches), None)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode("utf8")


def execute(request, root: Path):
    mode = request["mode"]
    inputs = {}
    for item in request["inputs"]:
        data = (root / "inputs" / item["path"]).read_bytes()
        require(sha256(data).hexdigest() == item["sha256"], "input changed")
        inputs[item["path"]] = data
    modules = sorted(name for name in inputs if not name.startswith("test_"))
    require(modules and set(inputs) == set(modules + ["test_" + n for n in modules]),
            "unpaired inputs")

    def check(files):
        return {n: outcomes(files[n], inputs["test_" + n], n[:-3], replay)
                for n in modules}

    def load(name):
        return json.loads((root / "dependencies" / name).read_bytes())

    if mode == "repair_diagnose":
        return {"baseline.json": encode(check(inputs))}
    if mode == "repair_propose":
        proposal = {}
        for name in modules:
            data, tests = inputs[name], inputs["test_" + name]
            if not all(r["passed"] for r in outcomes(data, tests, name[:-3])):
                found = propose(data, tests, name[:-3], 1)
                proposal[name] = found.decode("utf8") if found else None
        return {"proposal.json": encode(proposal)}

    baseline = load("diagnose/baseline.json")
    proposal = load("propose/proposal.json")
    require(baseline == check(inputs), "baseline mismatch")
    failed = sorted(n for n in modules if not all(r["passed"] for r in baseline[n]))
    require(failed and sorted(proposal) == failed, "no reproducible repair target")
    unresolved = [n for n in failed if proposal[n] is None]
    if mode == "repair_refine":
        candidate = proposal.copy()
        for name in unresolved:
            found = propose(inputs[name], inputs["test_" + name], name[:-3], 2)
            require(found, "no two-operator fix for " + name)
            candidate[name] = found.decode("utf8")
        return {"candidate.json": encode(candidate)}

    require(mode == "repair_accept", "unknown repair role")
    changes = load("refine/candidate.json")
    require(sorted(changes) == failed, "unexpected edit set")
    files = inputs.copy()
    for name in failed:
        data = changes[name].encode("utf8")
        if name not in unresolved:
            require(changes[name] == proposal[name], "proposal changed")
        require(data in variants(inputs[name], 2 if name in unresolved else 1),
                "edit exceeds approved scope")
        files[name] = data
    final = check(files)
    require(all(row["passed"] for rows in final.values() for row in rows), "regression")
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name in sorted(files):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, files[name])
    archive = stream.getvalue()
    patch = bytearray()
    for name in failed:
        for line in diff_bytes(unified_diff, inputs[name].splitlines(keepends=True),
                               files[name].splitlines(keepends=True),
                               ("a/" + name).encode(), ("b/" + name).encode()):
            patch.extend(line)
            if not line.endswith(b"\n"):
                patch.extend(b"\n\\ No newline at end of file\n")
    report = dict(schema="agenthub.repair-review/1", test_only=True, provider_requests=0,
                  inputs=request["inputs"], dependencies=request["dependencies"],
                  changed=failed, reworked=unresolved, before=baseline, after=final,
                  patch_sha256=sha256(patch).hexdigest(),
                  cases=sum(map(len, final.values())), archive_sha256=sha256(archive).hexdigest(),
                  failed_before=sum(not r["passed"] for rows in baseline.values() for r in rows),
                  failed_after=0)
    return {"candidate.zip": archive, "review.json": encode(report), "changes.patch": bytes(patch)}
