"""Trusted TEST_ONLY planner for Python/JSON public-key migrations."""
import ast
import json
import re


def run(context):
    goal = context["goal"].strip()
    match = re.fullmatch(r"(?:将|rename )([A-Za-z_]\w*)(?:重命名为| to )([A-Za-z_]\w*)", goal)
    if not match:
        raise ValueError("unsupported goal")
    old, new = match.groups()
    if old == new:
        raise ValueError("empty rename")
    paths = {"left": [], "right": []}
    for name, source in context["files"].items():
        if name.endswith(".py"):
            names = {node.id for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Name)}
            role = "left"
        elif name.endswith(".json"):
            names = set(json.loads(source).keys())
            role = "right"
        else:
            continue
        if old in names:
            if new in names:
                raise ValueError("existing target")
            paths[role].append(name)
    return {"assignments": {
        role: {"paths": sorted(items), "objective": json.dumps({"old": old, "new": new})}
        for role, items in paths.items()}}
