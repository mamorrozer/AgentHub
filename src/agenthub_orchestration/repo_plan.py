"""Deterministic read-only repository planning. Plans carry no execution authority."""
from __future__ import annotations

import ast
from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re

from n02 import protocol

_SKIP = {"venv", "node_modules", "__pycache__", "dist", "build", "target", "vendor"}
_EXTENSIONS = {".py", ".js", ".ts", ".java", ".cs", ".c", ".h", ".cpp", ".go", ".rs", ".tsx", ".jsx"}
_PRIVATE = re.compile(r"(?:^|[._-])(?:credentials?|secrets?|tokens?|passwords?|api_keys?|private_keys?)(?:[._-]|$)", re.I)
_WORD = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_FILE = re.compile(r"[\w./-]+\.(?:py|jsx?|tsx?|java|cs|cpp|go|rs|c|h)\b", re.ASCII)


def _inventory(root, issues, file_limit):
    """Read bounded Python text only. Other languages supply path evidence."""
    pending = [root]
    visited = 0
    remaining = 32 * 1024 * 1024
    while pending:
        folder = pending.pop()
        entries = []
        for path in folder.iterdir():
            visited += 1
            if visited > 20000:
                raise ValueError("repository exceeds entry limit")
            entries.append(path)
        for path in sorted(entries):
            rel = path.relative_to(root).as_posix()
            if (path.name.startswith(".") or path.name.lower() in _SKIP
                    or protocol._sensitive(rel) or _PRIVATE.search(path.name)
                    or path.is_symlink() or path.is_junction()):
                continue
            if path.is_dir():
                pending.append(path)
                continue
            if path.suffix not in _EXTENSIONS or not path.is_file():
                continue
            if path.suffix != ".py":
                yield rel, None, None
                continue
            meta = path.stat()
            if not meta.st_size and path.name == "__init__.py":
                continue
            if meta.st_size > file_limit or meta.st_nlink > 1 or len(rel) > 200:
                issues.add("unscanned_python")
                continue
            with path.open("rb") as fh:
                data = fh.read(file_limit + 1)
            remaining -= len(data)
            if remaining < 0 or len(data) != meta.st_size:
                raise ValueError("repository changed size or exceeds scan limit")
            try:
                tree = ast.parse(data.decode("utf-8-sig"))
            except (SyntaxError, ValueError, RecursionError):
                issues.add("unparsed_python")
                tree = None
            yield rel, tree, sha256(data).hexdigest()


def _module(path):
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[0] == "src":
        parts.pop(0)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(path, tree):
    package = _module(path).split(".")
    if not path.endswith("__init__.py"):
        package.pop()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            prefix = package[:len(package) - node.level + 1] if node.level else []
            base = ".".join(prefix + ([node.module] if node.module else []))
            yield base
            for alias in node.names:
                yield ".".join(filter(None, (base, alias.name)))


def _groups(edges):
    """Iterative Kosaraju traversal to keep circular imports in one write scope."""
    inverse = {name: set() for name in edges}
    for name, targets in edges.items():
        for target in targets:
            inverse[target].add(name)
    seen = set()
    order = []
    for start in sorted(edges):
        stack = [(start, False)]
        while stack:
            node, exiting = stack.pop()
            if exiting:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((other, False) for other in sorted(edges[node]))
    seen.clear()
    for start in reversed(order):
        if start in seen:
            continue
        members = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node not in seen:
                members.add(node)
                seen.add(node)
                stack.extend(inverse[node])
        yield sorted(members)


def plan_repository(root: Path, goal: str, *, advisory=False) -> dict:
    """Analyze an approved project content directory without importing project code."""
    root = Path(root)
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise ValueError("regular content directory required")
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 8000:
        raise ValueError("bounded goal required")
    issues = set()
    modules = defaultdict(set)
    symbols = {}
    imports = {}
    metrics = {}
    hashes = {}
    tests = set()
    # Local planning may index large test modules. Executable plans always
    # use the N02 per-file cap and pass scope_file again before admission.
    file_limit = 512 * 1024 if advisory else protocol.MAX_FILE_BYTES
    for path, tree, digest in _inventory(root, issues, file_limit):
        p = PurePosixPath(path)
        if p.name.startswith("test_") or p.stem.endswith("_test"):
            tests.add(path)
        elif p.suffix == ".py":
            modules[_module(path)].add(path)
        hashes[path] = digest
        if tree is not None:
            nodes = list(ast.walk(tree))
            metrics[path] = dict(
                functions=sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in nodes),
                decisions=sum(isinstance(n, (ast.If, ast.IfExp, ast.For, ast.While,
                                             ast.BoolOp, ast.ExceptHandler, ast.Match)) for n in nodes),
                assertions=sum(isinstance(n, ast.Assert) or (
                    isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr.startswith("assert")) for n in nodes))
        symbols[path] = {n.name.casefold() for n in tree.body if isinstance(
            n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))} if tree else set()
        imports[path] = set(_imports(path, tree)) if tree else set()
    sources = set(hashes) - tests
    edges = {p: {next(iter(modules[m])) for m in names if len(modules.get(m, ())) == 1} - {p}
             for p, names in imports.items()}
    mapped = defaultdict(list)
    coverage = defaultdict(set)
    indirect = defaultdict(set)
    for path, deps in edges.items():
        for dep in deps:
            indirect[dep].add(path)
    for test in sorted(tests):
        targets = edges[test]
        for target in targets:
            coverage[target].add(test)
        if len(targets) == 1:
            mapped[next(iter(targets))].append(test)
        else:
            issues.add("unmapped_test")

    # Explicit file references take precedence over broad symbol matches.
    explicit = _FILE.findall(goal.replace("\\", "/"))
    words = set(_WORD.findall(goal.casefold())) - {"fix", "test", "tests", "python", "src", "py"}
    selected = set()
    if explicit:
        for ref in explicit:
            matches = [p for p in hashes if p == ref or p.endswith("/" + ref)]
            if ref in hashes:
                matches = [ref]
            if len(matches) != 1:
                issues.add("unresolved_target")
                selected.clear()
                break
            selected.update(edges[matches[0]] if matches[0] in tests else matches)
    else:
        for path in hashes:
            p = PurePosixPath(path)
            if words & (symbols[path] | {p.stem.casefold(), *[d.casefold() for d in p.parts[:-1]]}):
                selected.update(edges[path] if path in tests else [path])
        if not selected:
            # A missing named target must not silently broaden into a repo-wide edit.
            generic = set("""
                please repair correct resolve failing failed failures failure broken
                regression regressions assertion assertions for in the all my our this
                project repository repo bug bugs across and of a unit modules
                errors error keeping preserve original behavior interface tests
            """.split())
            if words - generic:
                issues.add("unresolved_target")
            else:
                selected = set(mapped) or sources
    if not selected:
        issues.add("no_targets")
    if any(not coverage[p] for p in selected):
        issues.add("missing_tests")
    groups = list(_groups({p: edges[p] & selected for p in selected}))
    if any(len(group) > 1 for group in groups):
        issues.add("dependency_cycle")
    owner = {p: f"work_{i}" for i, group in enumerate(groups) for p in group}
    tasks = []
    waves = []
    pairs = []
    waiting = {}
    for group in groups:
        key = owner[group[0]]
        deps = set().union(*(edges[p] for p in group))
        checks = sorted(set().union(*(coverage[p] for p in group)))
        waiting[key] = dict(id=key, depends_on=sorted({owner[p] for p in deps & selected} - {key}),
                            inputs=sorted(set(group + checks) | deps), outputs=group,
                            acceptance=["pass " + t for t in checks] or ["supply regression tests before editing"])
    done = set()
    while waiting:
        wave = sorted(key for key, t in waiting.items() if done.issuperset(t["depends_on"]))
        if not wave:
            raise ValueError("dependency graph cannot make progress")
        waves.append(wave)
        for key in wave:
            t = waiting.pop(key)
            tasks.append(t)
            for path in t["outputs"]:
                pairs.extend(dict(source=path, test=test) for test in mapped[path])
        done.update(wave)
    acceptance = ["verify input hashes", "preserve original tests", "reject changes outside assigned files",
                  "independently replay all affected tests"]
    # Downstream consumers contribute regression checks, never edit rights.
    affected = selected.copy()
    frontier = list(selected)
    while frontier:
        for dependent in indirect[frontier.pop()] - affected:
            affected.add(dependent)
            frontier.append(dependent)
    all_tests = sorted(affected & tests)
    acceptance.extend("pass " + path for path in all_tests)
    tasks.append(dict(id="review", depends_on=sorted(done), inputs=sorted(selected | set(all_tests)),
                      outputs=[], acceptance=acceptance))
    waves.append(["review"])
    signals = dict(modules=len(selected), waves=len(waves), affected=len(affected),
                   tests=len(all_tests),
                   assertions=sum(metrics.get(p, {}).get("assertions", 0) for p in all_tests),
                   decisions=sum(metrics.get(p, {}).get("decisions", 0) for p in selected),
                   functions=sum(metrics.get(p, {}).get("functions", 0) for p in selected))
    if (signals["modules"] > 5 or signals["waves"] > 3 or "dependency_cycle" in issues
            or signals["decisions"] >= 12 or signals["affected"] > 12):
        complexity = "high"
    elif signals["modules"] > 1 or signals["tests"] > 1 or signals["decisions"] >= 3:
        complexity = "medium"
    else:
        complexity = "low"
    risk = "high" if issues or not pairs else complexity
    return dict(schema="agenthub.repository-plan/1", goal=goal, complexity=complexity, risk=risk, signals=signals,
                waves=waves, tasks=tasks, acceptance=acceptance, issues=sorted(issues),
                inventory=dict(files=len(hashes), tests=len(tests), selected=sorted(selected),
                               hashes={p: hashes[p] for p in sorted(selected | set(all_tests))}),
                repair_pairs=pairs)


def main(argv=None):
    """Generate a non-authorizing plan from the current checkout."""
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("goal")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        plan = plan_repository(args.root, args.goal, advisory=True)
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(plan=plan, mode="PLAN_ONLY", launches=0), ensure_ascii=False, indent=2))
    return int(not plan["inventory"]["selected"])


if __name__ == "__main__":
    raise SystemExit(main())
