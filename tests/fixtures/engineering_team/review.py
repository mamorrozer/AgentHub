"""Derive expected semantics from the original request, independently of the plan."""
import ast
import json


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate key")
    return dict(pairs)


def run(context):
    goal = context["goal"]
    if goal.startswith("rename "):
        old, new = goal[7:].split(" to ")
    else:
        old, new = goal[1:].split("重命名为")
    original, candidate = context["files"], context["candidate"]
    valid = set(original) == set(candidate)
    changes = set()
    for name, before in original.items():
        after = candidate[name]
        if name.endswith(".py"):
            compile(after, name, "exec", dont_inherit=True)
            tree = ast.parse(before)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id == old:
                    node.id = new
                    changes.add(name)
            valid &= ast.dump(tree) == ast.dump(ast.parse(after))
        elif name.endswith(".json"):
            expected = json.loads(before, object_pairs_hook=unique)
            if old in expected:
                expected[new] = expected.pop(old)
                changes.add(name)
            actual = json.loads(after, object_pairs_hook=unique)
            valid &= json.dumps(expected, sort_keys=True) == json.dumps(actual, sort_keys=True)
    changed = {name for name in original if candidate[name] != original[name]}
    return {"semantics": {"expected": True, "actual": valid},
            "scope": {"expected": True, "actual": changed == changes and bool(changes)}}
