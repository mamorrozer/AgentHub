"""Bounded, offline Python repairs. Parse project bytes, never run or import them."""
from __future__ import annotations

import ast
from io import BytesIO
from itertools import combinations, product
import operator
import tokenize


COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt,
           ">=": operator.ge, "==": operator.eq, "!=": operator.ne}
SYMBOL = dict(zip((ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq), COMPARE))
METHODS = {"lower": str.lower, "upper": str.upper, "strip": str.strip,
           "lstrip": str.lstrip, "rstrip": str.rstrip}
GROUPS = (tuple(COMPARE), ("and", "or"), ("lower", "upper"), ("strip", "lstrip", "rstrip"))


def require(condition, message="unsupported semantic repair syntax"):
    if not condition:
        raise ValueError(message)


def parse(data):
    require(isinstance(data, bytes) and len(data) <= 65536)
    try:
        require(tokenize.detect_encoding(BytesIO(data).readline)[0] == "utf-8")
        tree = ast.parse(data.decode("utf8"))
        require(sum(1 for _ in ast.walk(tree)) <= 3000)
        compile(tree, "<checked>", "exec", dont_inherit=True)
    except (SyntaxError, RecursionError, OverflowError) as exc:
        raise ValueError("invalid Python input") from exc
    return tree.body


def literal(node):
    if isinstance(node, ast.List):
        require(len(node.elts) <= 64 and not any(isinstance(n, ast.List) for n in node.elts))
        return [literal(n) for n in node.elts]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        require(isinstance(node.operand, ast.Constant) and type(node.operand.value) is int)
        return -literal(node.operand)
    require(isinstance(node, ast.Constant))
    v = node.value
    require(type(v) is bool or (type(v) is int and abs(v) <= 10**9)
            or (type(v) is str and len(v) <= 1024))
    if type(v) is str:
        v.encode("utf8")
    return v


def signature(fn):
    require(isinstance(fn, ast.FunctionDef))
    args = fn.args
    require(not (fn.decorator_list or fn.type_params or args.posonlyargs or args.defaults
                 or args.vararg or args.kwarg or args.kwonlyargs))
    for ann in [fn.returns, *(a.annotation for a in args.args)]:
        require(ann is None or isinstance(ann, ast.Name) and ann.id in ("str", "int", "list", "bool"))
    return [a.arg for a in args.args]


def function(source):
    body = parse(source)
    require(len(body) == 1)
    fn = body[0]
    names = signature(fn)
    require(1 <= len(names) <= 6 and len(fn.body) == 1 and isinstance(fn.body[0], ast.Return))
    expr = fn.body[0].value
    require(expr is not None and sum(1 for _ in ast.walk(expr)) <= 48)

    def validate(node):
        if isinstance(node, ast.Name):
            require(node.id in names)
        elif isinstance(node, ast.Compare):
            require(len(node.ops) == 1 and type(node.ops[0]) in SYMBOL)
            validate(node.left)
            validate(node.comparators[0])
        elif isinstance(node, ast.BoolOp):
            for child in node.values:
                validate(child)
        elif isinstance(node, ast.Call):
            require(isinstance(node.func, ast.Attribute) and node.func.attr in METHODS
                    and not node.args and not node.keywords)
            validate(node.func.value)
        elif isinstance(node, ast.Subscript):
            require(isinstance(node.slice, ast.Slice) and not node.slice.step)
            for bound in (node.slice.lower, node.slice.upper):
                require(bound is None or type(literal(bound)) is int)
            validate(node.value)
        else:
            literal(node)

    validate(expr)
    return fn.name, names, expr


def examples(data, module, name, arity):
    body = parse(data)
    require(body and isinstance(body[0], ast.ImportFrom))
    imp = body[0]
    require(not imp.level and imp.module == module and len(imp.names) == 1
            and imp.names[0].name == name and not imp.names[0].asname, "wrong test import")
    seen, rows = set(), []
    for item in body[1:]:
        if isinstance(item, ast.FunctionDef):
            require(not signature(item) and item.name.startswith("test_")
                    and item.name not in seen and item.name != name)
            seen.add(item.name)
            checks = item.body
        else:
            checks = [item]
        for check in checks:
            require(isinstance(check, ast.Assert) and not check.msg)
            test = check.test
            require(isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq))
            call = test.left
            require(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id == name and not call.keywords and len(call.args) == arity)
            rows.append(([literal(a) for a in call.args], literal(test.comparators[0])))
    require(2 <= len(rows) <= 64 and len({repr(args) for args, _ in rows}) >= 2, "need distinct cases")
    return rows


def evaluate(node, env):
    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.Compare):
        op = COMPARE[SYMBOL[type(node.ops[0])]]
        return op(evaluate(node.left, env), evaluate(node.comparators[0], env))
    if isinstance(node, ast.BoolOp):
        values = [evaluate(child, env) for child in node.values]
        require(all(type(v) is bool for v in values), "boolean operands required")
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.Call):
        return METHODS[node.func.attr](evaluate(node.func.value, env))
    if isinstance(node, ast.Subscript):
        lo, hi = node.slice.lower, node.slice.upper
        return evaluate(node.value, env)[literal(lo) if lo else None:literal(hi) if hi else None]
    return literal(node)


def replay(expr, env):
    """Postorder review interpreter, independent of the search evaluator."""
    values = {}
    for node in reversed(list(ast.walk(expr))):
        if isinstance(node, ast.Name):
            result = env[node.id]
        elif isinstance(node, ast.Compare):
            a, b = values[node.left], values[node.comparators[0]]
            op = node.ops[0]
            if isinstance(op, ast.Lt):
                result = a < b
            elif isinstance(op, ast.Gt):
                result = a > b
            elif isinstance(op, ast.LtE):
                result = a <= b
            elif isinstance(op, ast.GtE):
                result = a >= b
            elif isinstance(op, ast.Eq):
                result = a == b
            else:
                result = a != b
        elif isinstance(node, ast.BoolOp):
            operands = [values[n] for n in node.values]
            require(all(type(v) is bool for v in operands))
            result = False not in operands if isinstance(node.op, ast.And) else True in operands
        elif isinstance(node, ast.Call):
            s = values[node.func.value]
            require(type(s) is str)
            result = getattr(s, node.func.attr)()
        elif isinstance(node, ast.Subscript):
            seq = values[node.value]
            span = slice(values.get(node.slice.lower), values.get(node.slice.upper))
            items = [seq[i] for i in range(*span.indices(len(seq)))]
            result = "".join(items) if isinstance(seq, str) else items
        elif isinstance(node, (ast.Constant, ast.List, ast.UnaryOp)):
            result = literal(node)
        else:
            continue
        values[node] = result
    return values[expr]


def outcomes(source, tests, module, *, review=False):
    name, names, expr = function(source)
    rows = []
    for args, expected in examples(tests, module, name, len(names)):
        try:
            value = (replay if review else evaluate)(expr, dict(zip(names, args)))
        except TypeError as exc:
            raise ValueError("unsupported operand types") from exc
        rows.append(dict(args=args, expected=expected, actual=value,
                         passed=type(value) is type(expected) and value == expected))
    return rows


def variants(source, strategy):
    require(type(strategy) is int and strategy in (1, 2))
    _, _, expr = function(source)
    bounds = {(n.lineno, n.col_offset) for s in ast.walk(expr) if isinstance(s, ast.Slice)
              for n in (s.lower, s.upper) if isinstance(n, ast.Constant)}
    # AST columns are UTF-8 byte offsets. Tokens use character offsets.
    lines = source.decode("utf8").split("\n")
    edits = []
    tokens = list(tokenize.tokenize(BytesIO(source).readline))
    for i, token in enumerate(tokens):
        line, col = token.start
        text = token.string
        choices = ()
        if token.type == tokenize.OP and text in COMPARE or token.type == tokenize.NAME and (
                text in ("and", "or") or text in METHODS and tokens[i-1].string == "."):
            choices = next(group for group in GROUPS if text in group)
        elif token.type == tokenize.NUMBER and text.isdecimal() and (
                line, len(lines[line-1][:col].encode())) in bounds:
            choices = tuple(str(n) for n in (int(text)-1, int(text)+1) if 0 <= n <= 10**9)
        if choices:
            edits.append((line-1, col, token.end[1], [v for v in choices if v != text]))
    require(len(edits) <= 6, "mutation budget exceeded")
    for selected in combinations(edits, strategy):
        for changes in product(*(item[3] for item in selected)):
            modified = lines.copy()
            for (line, start, end, _), value in reversed(list(zip(selected, changes))):
                modified[line] = modified[line][:start] + value + modified[line][end:]
            yield "\n".join(modified).encode()


def allowed(original, candidate, strategy):
    function(candidate)
    return candidate in variants(original, strategy)


def propose(source, tests, module, strategy):
    if all(r["passed"] for r in outcomes(source, tests, module)):
        return None
    match = None
    for candidate in variants(source, strategy):
        try:
            rows = outcomes(candidate, tests, module)
        except ValueError:
            continue
        if all(row["passed"] for row in rows):
            require(match is None, "ambiguous semantic repair for " + module)
            match = candidate
    return match

