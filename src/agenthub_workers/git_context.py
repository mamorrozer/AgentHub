"""Automatic git-diff context and local header/interface dependency discovery.

Used by ``provider-setup.cmd run --from-git-diff`` / ``workflow-run --from-git-diff``
and ``agenthub_mcp`` (``ah_review_git_diff``) so主/external AI agents do not have to
manually enumerate dozens of ``--input`` paths.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
from collections import deque
from pathlib import Path
from typing import Any

from .manifest import _no_link_components, _regular_file, _safe_relpath, _sensitive
from .storage import sha256_file

GIT_CONTEXT_SCHEMA = "agenthub.git-diff-context/1"

DEFAULT_MAX_FILES = 24
MIN_MAX_FILES = 1
MAX_MAX_FILES = 100

DEFAULT_MAX_TOTAL_BYTES = 512 * 1024  # 512 KiB
MIN_MAX_TOTAL_BYTES = 1024
MAX_MAX_TOTAL_BYTES = 8 * 1024 * 1024  # 8 MiB

DEFAULT_MAX_FILE_BYTES = 128 * 1024  # 128 KiB
MAX_INDEX_FILES = 8000
MAX_DIFF_STAT_CHARS = 4000

DEFAULT_DEP_SUMMARY_MODE = "summary"
VALID_DEP_SUMMARY_MODES = ("summary", "full")
DEFAULT_DEP_SUMMARY_MAX_CHARS = 4096

EXCLUDED_DIR_NAMES = frozenset({
    ".git",
    ".agenthub_personal",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "build",
    "dist",
    ".cache",
    "target",
})

BINARY_SUFFIXES = frozenset({
    ".exe", ".dll", ".so", ".dylib", ".o", ".obj", ".a", ".lib",
    ".bin", ".out", ".elf", ".hex",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp",
    ".pdf", ".zip", ".7z", ".tar", ".gz", ".whl",
    ".pyc", ".pyd", ".sqlite", ".sqlite3", ".db",
    ".woff", ".woff2", ".ttf", ".otf",
    ".mp3", ".mp4", ".wav",
})

INTERFACE_SUFFIXES = frozenset({".h", ".hh", ".hpp", ".hxx", ".pyi"})
_C_CPP_SUFFIXES = frozenset({".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".ino"})
_PY_SUFFIXES = frozenset({".py", ".pyi"})
_JS_TS_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})
_RUST_SUFFIXES = frozenset({".rs"})

_C_INCLUDE_RE = re.compile(r'^\s*#\s*include\s*([<"])([^>"]+)[>"]', re.MULTILINE)
_PY_FROM_RE = re.compile(r'^\s*from\s+(\.+[A-Za-z0-9_.]*|[A-Za-z0-9_.]+)\s+import\s+([^\n#]+)', re.MULTILINE)
_PY_IMPORT_RE = re.compile(r'^\s*import\s+([A-Za-z0-9_.]+(?:\s*,\s*[A-Za-z0-9_.]+)*)', re.MULTILINE)
_JS_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"](\.[^'"]+)['"]"""
    r"""|require\(\s*['"](\.[^'"]+)['"]\s*\)""",
    re.MULTILINE,
)
_RUST_MOD_RE = re.compile(r'^\s*(?:pub\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*;', re.MULTILINE)


def _run_git(cwd: Path, args: list[str], *, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _has_excluded_dir(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    return any(part in EXCLUDED_DIR_NAMES for part in parts[:-1]) or (
        len(parts) == 1 and parts[0] in EXCLUDED_DIR_NAMES
    )


def _is_interface_file(rel_posix: str) -> bool:
    low = rel_posix.lower()
    if low.endswith(".d.ts"):
        return True
    return Path(low).suffix in INTERFACE_SUFFIXES


def _is_binary_file(path: Path) -> bool:
    if path.suffix.lower() in BINARY_SUFFIXES:
        return True
    try:
        with path.open("rb") as fh:
            chunk = fh.read(4096)
        return b"\x00" in chunk
    except OSError:
        return True


def _validate_base_ref(base_ref: str) -> str:
    cleaned = base_ref.strip()
    if not cleaned:
        raise ValueError("INVALID_BASE_REF: base_ref must not be empty")
    if cleaned.startswith("-") or "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"INVALID_BASE_REF: {base_ref!r}")
    return cleaned


def _repo_rel_to_project_rel(
    repo_rel: str,
    project_prefix: str,
    skipped: dict[str, list[str]],
) -> str | None:
    norm = repo_rel.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return None
    if project_prefix:
        prefix_slash = project_prefix + "/"
        if norm == project_prefix:
            return None
        if not norm.startswith(prefix_slash):
            skipped["outside_project"].append(norm)
            return None
        rel = norm[len(prefix_slash):]
    else:
        rel = norm
    if _has_excluded_dir(rel):
        return None
    return rel


def _parse_git_lines(stdout: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in stdout.splitlines():
        line = raw.strip()
        if line and line not in seen:
            seen.add(line)
            out.append(line)
    return out


def _discover_git_changed_paths(
    project: Path,
    base_ref: str | None,
    skipped: dict[str, list[str]],
) -> dict[str, Any]:
    top = _run_git(project, ["rev-parse", "--show-toplevel"])
    if top.returncode != 0 or not top.stdout.strip():
        raise ValueError("GIT_REPO_REQUIRED: project is not inside a git repository")
    repo_root = Path(top.stdout.strip()).resolve()
    try:
        rel_proj = project.resolve().relative_to(repo_root).as_posix()
        project_prefix = "" if rel_proj == "." else rel_proj.strip("/")
    except ValueError as exc:
        raise ValueError("GIT_REPO_REQUIRED: project is outside git repository root") from exc

    def filter_paths(raw_paths: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in raw_paths:
            rel = _repo_rel_to_project_rel(raw, project_prefix, skipped)
            if rel and rel not in seen:
                seen.add(rel)
                out.append(rel)
        return out

    has_head = _run_git(project, ["rev-parse", "--verify", "HEAD"]).returncode == 0
    scope_args = ["--", project_prefix] if project_prefix else []

    if base_ref is not None and base_ref.strip() not in ("", "AUTO"):
        ref = _validate_base_ref(base_ref)
        diff_proc = _run_git(
            project,
            ["diff", "--name-only", "--diff-filter=ACMRTUXB", ref, *scope_args],
        )
        if diff_proc.returncode != 0:
            detail = (diff_proc.stderr or diff_proc.stdout or "").strip()
            raise ValueError(f"GIT_DIFF_FAILED: {detail or ref}")
        raw_changed = _parse_git_lines(diff_proc.stdout)
        if ".." not in ref:
            untracked = _run_git(
                project,
                ["ls-files", "--others", "--exclude-standard", *scope_args],
            )
            if untracked.returncode == 0:
                for p in _parse_git_lines(untracked.stdout):
                    if p not in raw_changed:
                        raw_changed.append(p)
        stat_proc = _run_git(project, ["diff", "--stat", ref, *scope_args])
        diff_stat = (stat_proc.stdout or "").strip()[:MAX_DIFF_STAT_CHARS]
        return {
            "repo_root": str(repo_root),
            "mode": "explicit_ref",
            "base_ref": ref,
            "changed_paths": filter_paths(raw_changed),
            "diff_stat": diff_stat,
        }

    # Auto mode: working tree (+ staged + untracked) first, then HEAD~1..HEAD, then root commit
    if has_head:
        wt_proc = _run_git(
            project,
            ["diff", "--name-only", "--diff-filter=ACMRTUXB", "HEAD", *scope_args],
        )
        wt_paths = _parse_git_lines(wt_proc.stdout) if wt_proc.returncode == 0 else []
    else:
        wt_proc = _run_git(
            project,
            ["diff", "--cached", "--name-only", "--diff-filter=ACMRTUXB", *scope_args],
        )
        wt_paths = _parse_git_lines(wt_proc.stdout) if wt_proc.returncode == 0 else []

    untracked_proc = _run_git(
        project,
        ["ls-files", "--others", "--exclude-standard", *scope_args],
    )
    if untracked_proc.returncode == 0:
        for p in _parse_git_lines(untracked_proc.stdout):
            if p not in wt_paths:
                wt_paths.append(p)

    wt_filtered = filter_paths(wt_paths)
    if wt_filtered:
        stat_args = ["diff", "--stat", "HEAD", *scope_args] if has_head else ["diff", "--cached", "--stat", *scope_args]
        stat_proc = _run_git(project, stat_args)
        diff_stat = (stat_proc.stdout or "").strip()[:MAX_DIFF_STAT_CHARS]
        return {
            "repo_root": str(repo_root),
            "mode": "working_tree",
            "base_ref": "HEAD" if has_head else "INDEX",
            "changed_paths": wt_filtered,
            "diff_stat": diff_stat,
        }

    if has_head:
        has_parent = _run_git(project, ["rev-parse", "--verify", "HEAD~1"]).returncode == 0
        if has_parent:
            c_proc = _run_git(
                project,
                ["diff", "--name-only", "--diff-filter=ACMRTUXB", "HEAD~1", "HEAD", *scope_args],
            )
            c_paths = filter_paths(_parse_git_lines(c_proc.stdout) if c_proc.returncode == 0 else [])
            stat_proc = _run_git(project, ["diff", "--stat", "HEAD~1", "HEAD", *scope_args])
            return {
                "repo_root": str(repo_root),
                "mode": "commit_range",
                "base_ref": "HEAD~1",
                "changed_paths": c_paths,
                "diff_stat": (stat_proc.stdout or "").strip()[:MAX_DIFF_STAT_CHARS],
            }

        root_proc = _run_git(
            project,
            ["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "--diff-filter=ACMRTUXB", "HEAD", *scope_args],
        )
        r_paths = filter_paths(_parse_git_lines(root_proc.stdout) if root_proc.returncode == 0 else [])
        stat_proc = _run_git(project, ["show", "--stat", "--oneline", "HEAD", *scope_args])
        return {
            "repo_root": str(repo_root),
            "mode": "root_commit",
            "base_ref": "HEAD",
            "changed_paths": r_paths,
            "diff_stat": (stat_proc.stdout or "").strip()[:MAX_DIFF_STAT_CHARS],
        }

    return {
        "repo_root": str(repo_root),
        "mode": "working_tree",
        "base_ref": "INDEX",
        "changed_paths": [],
        "diff_stat": "",
    }


def _build_project_file_index(project: Path) -> list[str]:
    indexed: list[str] = []
    for dirpath, dirnames, filenames in os.walk(project, followlinks=False):
        cur = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in EXCLUDED_DIR_NAMES:
                continue
            cand_dir = cur / d
            if cand_dir.is_symlink() or (hasattr(cand_dir, "is_junction") and cand_dir.is_junction()):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            fpath = cur / fname
            if fpath.is_symlink():
                continue
            try:
                rel = fpath.relative_to(project).as_posix()
            except ValueError:
                continue
            indexed.append(rel)
            if len(indexed) >= MAX_INDEX_FILES:
                return indexed
    return indexed


def _resolve_candidate_path(project: Path, candidate: Path) -> str | None:
    try:
        resolved = _no_link_components(candidate, project)
    except Exception:
        return None
    if not _regular_file(resolved):
        return None
    try:
        rel = resolved.relative_to(project).as_posix()
    except ValueError:
        return None
    if _has_excluded_dir(rel):
        return None
    return _safe_relpath(rel)


def _resolve_c_cpp_includes(
    project: Path,
    src_rel: str,
    text: str,
    file_index: list[str],
) -> list[str]:
    src_parent = (project / src_rel).parent
    results: list[str] = []
    seen: set[str] = set()
    for _, inc_raw in _C_INCLUDE_RE.findall(text):
        inc = inc_raw.strip().replace("\\", "/")
        if not inc or inc.startswith("/") or ":" in inc:
            continue
        candidates = [
            src_parent / inc,
            project / inc,
            *(project / root / inc for root in ("include", "inc", "src", "core", "lib")),
        ]
        matched: str | None = None
        for cand in candidates:
            matched = _resolve_candidate_path(project, cand)
            if matched:
                break
        if not matched:
            suffix = "/" + inc.lstrip("./")
            suffix_matches = [
                p for p in file_index
                if p == inc or p.endswith(suffix)
            ]
            if suffix_matches:
                suffix_matches.sort(
                    key=lambda p: (
                        0 if (p.startswith("include/") or "/include/" in p or p.startswith("inc/") or "/inc/" in p) else 1,
                        len(p),
                        p,
                    )
                )
                matched = _resolve_candidate_path(project, project / suffix_matches[0])
        if matched and matched not in seen:
            seen.add(matched)
            results.append(matched)
    return results


def _resolve_python_imports(project: Path, src_rel: str, text: str) -> list[str]:
    src_path = project / src_rel
    src_parent = src_path.parent
    results: list[str] = []
    seen: set[str] = set()

    def try_module_candidates(base_dir: Path, mod_parts: list[str]) -> str | None:
        if not mod_parts:
            return None
        mod_path = base_dir.joinpath(*mod_parts)
        for cand in (
            mod_path.with_suffix(".py"),
            mod_path.with_suffix(".pyi"),
            mod_path / "__init__.py",
            mod_path / "__init__.pyi",
        ):
            hit = _resolve_candidate_path(project, cand)
            if hit:
                return hit
        return None

    search_roots: list[Path] = [project, project / "src"]
    cur = src_parent
    while True:
        if cur not in search_roots:
            search_roots.append(cur)
        if cur == project or cur.parent == cur:
            break
        cur = cur.parent

    for mod_spec, imported_names in _PY_FROM_RE.findall(text):
        spec = mod_spec.strip()
        dots = len(spec) - len(spec.lstrip("."))
        tail = spec.lstrip(".")
        mod_parts = [p for p in tail.split(".") if p] if tail else []
        names = [
            n.strip().split(" as ")[0].strip()
            for n in imported_names.replace("(", "").replace(")", "").split(",")
            if n.strip() and n.strip() != "*"
        ]
        if dots > 0:
            anchor = src_parent
            for _ in range(dots - 1):
                anchor = anchor.parent
            try:
                anchor.resolve().relative_to(project.resolve())
            except ValueError:
                continue
            hit = try_module_candidates(anchor, mod_parts)
            if hit and hit not in seen:
                seen.add(hit)
                results.append(hit)
            for name in names:
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                    sub_hit = try_module_candidates(anchor, [*mod_parts, name])
                    if sub_hit and sub_hit not in seen:
                        seen.add(sub_hit)
                        results.append(sub_hit)
        else:
            for root in search_roots:
                hit = try_module_candidates(root, mod_parts)
                if hit and hit not in seen:
                    seen.add(hit)
                    results.append(hit)
                    break
            for name in names:
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                    for root in search_roots:
                        sub_hit = try_module_candidates(root, [*mod_parts, name])
                        if sub_hit and sub_hit not in seen:
                            seen.add(sub_hit)
                            results.append(sub_hit)
                            break

    for mod_list in _PY_IMPORT_RE.findall(text):
        for raw_mod in mod_list.split(","):
            mod_name = raw_mod.strip().split(" as ")[0].strip()
            if not mod_name:
                continue
            mod_parts = [p for p in mod_name.split(".") if p]
            for root in search_roots:
                hit = try_module_candidates(root, mod_parts)
                if hit and hit not in seen:
                    seen.add(hit)
                    results.append(hit)
                    break

    return results


def _resolve_js_ts_imports(project: Path, src_rel: str, text: str) -> list[str]:
    src_parent = (project / src_rel).parent
    results: list[str] = []
    seen: set[str] = set()
    exts = ("", ".ts", ".tsx", ".d.ts", ".js", ".jsx", ".mjs", ".cjs",
            "/index.ts", "/index.tsx", "/index.d.ts", "/index.js")
    for m1, m2 in _JS_IMPORT_RE.findall(text):
        spec = (m1 or m2 or "").strip()
        if not spec or not spec.startswith("."):
            continue
        for ext in exts:
            cand = Path(str(src_parent / spec) + ext)
            hit = _resolve_candidate_path(project, cand)
            if hit and hit not in seen:
                seen.add(hit)
                results.append(hit)
                break
    return results


def _resolve_rust_mods(project: Path, src_rel: str, text: str) -> list[str]:
    src_path = project / src_rel
    base_dir = src_path.parent if src_path.name in ("lib.rs", "main.rs", "mod.rs") else src_path.parent / src_path.stem
    results: list[str] = []
    seen: set[str] = set()
    for mod_name in _RUST_MOD_RE.findall(text):
        for cand in (base_dir / f"{mod_name}.rs", base_dir / mod_name / "mod.rs"):
            hit = _resolve_candidate_path(project, cand)
            if hit and hit not in seen:
                seen.add(hit)
                results.append(hit)
                break
    return results


def _extract_direct_deps(
    project: Path,
    src_rel: str,
    file_index: list[str],
    max_file_bytes: int,
) -> list[str]:
    path = project / src_rel
    try:
        if not _regular_file(path) or path.stat().st_size > max_file_bytes or _is_binary_file(path):
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    suffix = path.suffix.lower()
    if suffix in _C_CPP_SUFFIXES:
        return _resolve_c_cpp_includes(project, src_rel, text, file_index)
    if suffix in _PY_SUFFIXES:
        return _resolve_python_imports(project, src_rel, text)
    if suffix in _JS_TS_SUFFIXES:
        return _resolve_js_ts_imports(project, src_rel, text)
    if suffix in _RUST_SUFFIXES:
        return _resolve_rust_mods(project, src_rel, text)
    return []


def _discover_local_dependencies_with_depth(
    project: Path,
    seed_files: list[str],
    *,
    max_depth: int = 2,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> list[tuple[str, int]]:
    if not seed_files or max_depth < 1:
        return []
    file_index = _build_project_file_index(project)
    visited: set[str] = set(seed_files)
    queue: deque[tuple[str, int]] = deque((rel, 0) for rel in seed_files)
    by_depth: dict[int, list[str]] = {}

    while queue:
        cur_rel, depth = queue.popleft()
        if depth >= max_depth:
            continue
        deps = _extract_direct_deps(project, cur_rel, file_index, max_file_bytes)
        for dep in deps:
            if dep in visited:
                continue
            visited.add(dep)
            next_depth = depth + 1
            by_depth.setdefault(next_depth, []).append(dep)
            if next_depth < max_depth:
                queue.append((dep, next_depth))

    ordered: list[tuple[str, int]] = []
    for depth in sorted(by_depth):
        level = sorted(by_depth[depth], key=lambda p: (0 if _is_interface_file(p) else 1, p))
        for dep in level:
            ordered.append((dep, depth))
    return ordered


def _discover_local_dependencies(
    project: Path,
    seed_files: list[str],
    *,
    max_depth: int = 2,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> list[str]:
    return [
        dep
        for dep, _ in _discover_local_dependencies_with_depth(
            project,
            seed_files,
            max_depth=max_depth,
            max_file_bytes=max_file_bytes,
        )
    ]


def _cap_summary_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    suffix = "\n... [truncated]"
    keep = max(0, max_chars - len(suffix))
    return text[:keep].rstrip() + suffix


def _format_py_arg(arg: ast.arg, default: ast.expr | None = None) -> str:
    piece = arg.arg
    if arg.annotation is not None:
        try:
            piece += f": {ast.unparse(arg.annotation)}"
        except Exception:
            pass
    if default is not None:
        try:
            piece += f" = {ast.unparse(default)}"
        except Exception:
            piece += " = ..."
    return piece


def _format_py_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = node.args
    parts: list[str] = []
    pos_all = list(args.posonlyargs) + list(args.args)
    num_pos = len(pos_all)
    num_def = len(args.defaults)
    first_def_idx = num_pos - num_def
    for idx, arg in enumerate(pos_all):
        default = args.defaults[idx - first_def_idx] if idx >= first_def_idx else None
        parts.append(_format_py_arg(arg, default))
        if args.posonlyargs and idx == len(args.posonlyargs) - 1:
            parts.append("/")
    if args.vararg is not None:
        parts.append("*" + _format_py_arg(args.vararg))
    elif args.kwonlyargs:
        parts.append("*")
    for kw_arg, kw_def in zip(args.kwonlyargs, args.kw_defaults):
        parts.append(_format_py_arg(kw_arg, kw_def))
    if args.kwarg is not None:
        parts.append("**" + _format_py_arg(args.kwarg))
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    ret = ""
    if node.returns is not None:
        try:
            ret = f" -> {ast.unparse(node.returns)}"
        except Exception:
            ret = ""
    return f"{prefix} {node.name}({', '.join(parts)}){ret}: ..."


def _summarize_python_text(text: str) -> str:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        lines: list[str] = []
        for raw in text.splitlines():
            stripped = raw.strip()
            if re.match(r"^(?:async\s+def|def|class)\s+", stripped) or re.match(r"^[A-Z][A-Z0-9_]*\s*[:=]", stripped):
                lines.append(raw.rstrip())
        return "\n".join(lines) if lines else text[:512]

    out: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(_format_py_signature(node))
        elif isinstance(node, ast.ClassDef):
            bases = []
            for b in node.bases:
                try:
                    bases.append(ast.unparse(b))
                except Exception:
                    pass
            base_str = f"({', '.join(bases)})" if bases else ""
            out.append(f"class {node.name}{base_str}:")
            method_count = 0
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append("    " + _format_py_signature(item))
                    method_count += 1
            if method_count == 0:
                out.append("    ...")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and (target.id.isupper() or target.id.startswith("DEFAULT_")):
                    try:
                        out.append(f"{target.id} = {ast.unparse(node.value)}")
                    except Exception:
                        out.append(f"{target.id} = ...")
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
            if name.isupper() or name.startswith("DEFAULT_") or (
                isinstance(node.annotation, ast.Name) and node.annotation.id == "TypeAlias"
            ):
                try:
                    ann = ast.unparse(node.annotation)
                    out.append(f"{name}: {ann}")
                except Exception:
                    out.append(f"{name}: ...")
    return "\n".join(out)


def _summarize_c_cpp_text(text: str) -> str:
    out: list[str] = []
    brace_depth = 0
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if brace_depth == 0:
            if s.startswith(("#pragma", "#define", "#ifndef", "#ifdef", "#endif")):
                out.append(s)
            elif s.startswith("#include") and '"' in s:
                out.append(s)
            elif re.match(r"^(?:namespace|template|class|struct|enum|union|typedef|using)\b", s):
                out.append(s.rstrip("{").rstrip() + (" { ... }" if "{" in s and "}" not in s else ""))
            elif re.match(r"^[A-Za-z_~][A-Za-z0-9_:<>*&\s]+\([^;]*\)\s*(?:const|noexcept|override|final|\s)*(?:;|{)", s):
                sig = s.split("{", 1)[0].rstrip()
                out.append(sig + (";" if sig.endswith(")") and not s.endswith(";") else ""))
        brace_depth += s.count("{") - s.count("}")
        if brace_depth < 0:
            brace_depth = 0
    return "\n".join(out)


def _summarize_js_ts_text(text: str) -> str:
    out: list[str] = []
    brace_depth = 0
    pat = re.compile(r"^(?:export\s+)?(?:declare\s+)?(?:default\s+)?(?:async\s+)?(?:interface|type|class|enum|function|const|let|var)\b")
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if brace_depth == 0 and pat.match(s):
            if "{" in s and "}" not in s:
                out.append(s.split("{", 1)[0].rstrip() + " { ... }")
            else:
                out.append(s)
        brace_depth += s.count("{") - s.count("}")
        if brace_depth < 0:
            brace_depth = 0
    return "\n".join(out)


def _summarize_rust_text(text: str) -> str:
    out: list[str] = []
    brace_depth = 0
    pat = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:fn|struct|enum|trait|impl|type|mod|const)\b")
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if brace_depth == 0 and pat.match(s):
            if "{" in s and "}" not in s:
                out.append(s.split("{", 1)[0].rstrip() + " { ... }")
            else:
                out.append(s)
        brace_depth += s.count("{") - s.count("}")
        if brace_depth < 0:
            brace_depth = 0
    return "\n".join(out)


def _extract_signature_summary(
    path: Path,
    rel: str,
    *,
    max_chars: int = DEFAULT_DEP_SUMMARY_MAX_CHARS,
) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    suffix = path.suffix.lower()
    if suffix in _PY_SUFFIXES:
        body = _summarize_python_text(text)
    elif suffix in _C_CPP_SUFFIXES:
        body = _summarize_c_cpp_text(text)
    elif suffix in _JS_TS_SUFFIXES or rel.lower().endswith(".d.ts"):
        body = _summarize_js_ts_text(text)
    elif suffix in _RUST_SUFFIXES:
        body = _summarize_rust_text(text)
    else:
        body = "\n".join(ln.rstrip() for ln in text.splitlines() if ln.strip())

    if not body.strip():
        body = "\n".join(ln.rstrip() for ln in text.splitlines()[:20] if ln.strip())
    return _cap_summary_text(body.strip(), max_chars)


def _validate_candidate_file(
    project: Path,
    raw_rel: str,
    *,
    max_file_bytes: int,
    skipped: dict[str, list[str]],
    enforce_size_limit: bool = True,
) -> tuple[str | None, int]:
    raw_norm = str(raw_rel or "").strip().replace("\\", "/")
    if raw_norm and _sensitive(raw_norm):
        skipped["sensitive"].append(raw_norm)
        return None, 0
    norm = _safe_relpath(raw_norm)
    if not norm:
        skipped["invalid_or_missing"].append(str(raw_rel))
        return None, 0
    if _sensitive(norm):
        skipped["sensitive"].append(norm)
        return None, 0
    candidate = project / norm
    try:
        resolved = _no_link_components(candidate, project)
    except Exception:
        skipped["invalid_or_missing"].append(norm)
        return None, 0
    if not _regular_file(resolved):
        skipped["invalid_or_missing"].append(norm)
        return None, 0
    size = resolved.stat().st_size
    if _is_binary_file(resolved):
        skipped["binary"].append(norm)
        return None, 0
    if enforce_size_limit and size > max_file_bytes:
        skipped["too_large"].append(norm)
        return None, 0
    return norm, size


def collect_git_diff_context(
    project: Path | str,
    *,
    base_ref: str | None = None,
    explicit_inputs: list[str] | None = None,
    include_deps: bool = True,
    max_files: int = DEFAULT_MAX_FILES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    dep_summary_mode: str = DEFAULT_DEP_SUMMARY_MODE,
) -> dict[str, Any]:
    """Discover changed files via git diff plus bounded local header/interface deps."""
    proj = Path(project).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f"project directory does not exist: {proj}")
    if not MIN_MAX_FILES <= int(max_files) <= MAX_MAX_FILES:
        raise ValueError(f"max_files must be between {MIN_MAX_FILES} and {MAX_MAX_FILES}")
    if not MIN_MAX_TOTAL_BYTES <= int(max_total_bytes) <= MAX_MAX_TOTAL_BYTES:
        raise ValueError(
            f"max_total_bytes must be between {MIN_MAX_TOTAL_BYTES} and {MAX_MAX_TOTAL_BYTES}"
        )
    dep_mode = str(dep_summary_mode or DEFAULT_DEP_SUMMARY_MODE).strip().lower()
    if dep_mode not in VALID_DEP_SUMMARY_MODES:
        raise ValueError(f"dep_summary_mode must be one of {VALID_DEP_SUMMARY_MODES}")
    max_files = int(max_files)
    max_total_bytes = int(max_total_bytes)
    max_file_bytes = int(max_file_bytes)

    skipped: dict[str, list[str]] = {
        "sensitive": [],
        "binary": [],
        "too_large": [],
        "outside_project": [],
        "invalid_or_missing": [],
        "budget_exceeded": [],
    }

    git_info = _discover_git_changed_paths(proj, base_ref, skipped)

    valid_explicit: list[tuple[str, int]] = []
    seen: set[str] = set()
    for raw in explicit_inputs or []:
        rel, size = _validate_candidate_file(
            proj,
            str(raw or ""),
            max_file_bytes=max_file_bytes,
            skipped=skipped,
            enforce_size_limit=False,
        )
        if rel and rel not in seen:
            seen.add(rel)
            valid_explicit.append((rel, size))

    valid_changed: list[tuple[str, int]] = []
    for raw in git_info["changed_paths"]:
        if raw in seen:
            continue
        rel, size = _validate_candidate_file(
            proj,
            raw,
            max_file_bytes=max_file_bytes,
            skipped=skipped,
            enforce_size_limit=True,
        )
        if rel and rel not in seen:
            seen.add(rel)
            valid_changed.append((rel, size))

    dep_candidates: list[tuple[str, int]] = []
    if include_deps:
        seeds = [r for r, _ in valid_changed] + [r for r, _ in valid_explicit]
        dep_candidates = _discover_local_dependencies_with_depth(
            proj,
            seeds,
            max_depth=2,
            max_file_bytes=max_file_bytes,
        )

    valid_deps: list[tuple[str, int, int]] = []
    for raw, depth in dep_candidates:
        if raw in seen:
            continue
        rel, size = _validate_candidate_file(
            proj,
            raw,
            max_file_bytes=max_file_bytes,
            skipped=skipped,
            enforce_size_limit=True,
        )
        if rel and rel not in seen:
            seen.add(rel)
            valid_deps.append((rel, size, depth))

    inputs: list[str] = []
    included_explicit: list[str] = []
    included_changed: list[str] = []
    included_deps: list[str] = []
    summarized_deps: list[str] = []
    dependency_summaries: list[dict[str, Any]] = []
    raw_dep_bytes = 0
    summary_dep_bytes = 0
    total_bytes = 0
    truncated = False

    for rel, size in valid_explicit:
        inputs.append(rel)
        included_explicit.append(rel)
        total_bytes += size

    for rel, size in valid_changed:
        if len(inputs) >= max_files or (total_bytes + size > max_total_bytes and len(inputs) > 0):
            skipped["budget_exceeded"].append(rel)
            truncated = True
            continue
        if total_bytes + size > max_total_bytes:
            skipped["too_large"].append(rel)
            truncated = True
            continue
        inputs.append(rel)
        included_changed.append(rel)
        total_bytes += size

    for rel, size, depth in valid_deps:
        tracked_count = len(inputs) + len(summarized_deps)
        should_summarize = (
            dep_mode == "summary"
            and depth >= 2
            and not (_is_interface_file(rel) and size <= DEFAULT_DEP_SUMMARY_MAX_CHARS)
        )
        if should_summarize:
            summary_text = _extract_signature_summary(proj / rel, rel)
            s_bytes = len(summary_text.encode("utf-8"))
            if tracked_count >= max_files or (total_bytes + s_bytes > max_total_bytes):
                skipped["budget_exceeded"].append(rel)
                truncated = True
                continue
            included_deps.append(rel)
            summarized_deps.append(rel)
            dependency_summaries.append({
                "relpath": rel,
                "depth": depth,
                "is_interface": _is_interface_file(rel),
                "original_bytes": size,
                "summary_bytes": s_bytes,
                "saved_bytes": max(0, size - s_bytes),
                "summary": summary_text,
            })
            raw_dep_bytes += size
            summary_dep_bytes += s_bytes
            total_bytes += s_bytes
            continue

        if tracked_count >= max_files or (total_bytes + size > max_total_bytes):
            skipped["budget_exceeded"].append(rel)
            truncated = True
            continue
        inputs.append(rel)
        included_deps.append(rel)
        total_bytes += size

    return {
        "schema": GIT_CONTEXT_SCHEMA,
        "project": str(proj),
        "repo_root": git_info["repo_root"],
        "mode": git_info["mode"],
        "base_ref": git_info["base_ref"],
        "changed_files": included_changed,
        "dependency_files": included_deps,
        "summarized_dependencies": summarized_deps,
        "dependency_summaries": dependency_summaries,
        "summary_stats": {
            "mode": dep_mode,
            "summarized_count": len(dependency_summaries),
            "raw_bytes": raw_dep_bytes,
            "summary_bytes": summary_dep_bytes,
            "saved_bytes": max(0, raw_dep_bytes - summary_dep_bytes),
        },
        "explicit_inputs": included_explicit,
        "inputs": inputs,
        "total_bytes": total_bytes,
        "limits": {
            "max_files": max_files,
            "max_total_bytes": max_total_bytes,
            "max_file_bytes": max_file_bytes,
            "include_deps": bool(include_deps),
            "dep_summary_mode": dep_mode,
        },
        "truncated": truncated,
        "skipped": skipped,
        "diff_stat": git_info["diff_stat"],
    }


def format_dependency_summaries(ctx: dict[str, Any], *, max_chars: int = 8000) -> str:
    """Format 2-hop dependency signature summaries as a compact prompt section."""
    summaries = ctx.get("dependency_summaries") or []
    if not summaries:
        return ""
    lines = ["2-hop dependency signature summaries (abbreviated to save quota):"]
    for item in summaries:
        rel = item.get("relpath") or ""
        orig = item.get("original_bytes") or 0
        sbytes = item.get("summary_bytes") or 0
        body = str(item.get("summary") or "").strip()
        lines.append(f"### {rel} (depth={item.get('depth', 2)}, {orig}B -> {sbytes}B)")
        if body:
            lines.append(body)
    return _cap_summary_text("\n".join(lines), max_chars)


def compute_diff_fingerprint(project: Path | str, ctx: dict[str, Any]) -> dict[str, str]:
    """Compute stable `(repo_head_sha, diff_hash)` fingerprint for review caching."""
    proj = Path(project).resolve()
    head_proc = _run_git(proj, ["rev-parse", "HEAD"])
    repo_head_sha = (head_proc.stdout or "").strip() if head_proc.returncode == 0 else "NO_HEAD"
    if not repo_head_sha:
        repo_head_sha = "NO_HEAD"

    mode = str(ctx.get("mode") or "")
    base_ref = str(ctx.get("base_ref") or "")
    diff_raw = ""
    if mode == "working_tree":
        if base_ref == "HEAD":
            p = _run_git(proj, ["diff", "HEAD"])
            diff_raw = p.stdout if p.returncode == 0 else ""
        else:
            p = _run_git(proj, ["diff", "--cached"])
            diff_raw = p.stdout if p.returncode == 0 else ""
    elif mode == "commit_range":
        p = _run_git(proj, ["diff", "HEAD~1", "HEAD"])
        diff_raw = p.stdout if p.returncode == 0 else ""
    elif mode == "explicit_ref" and base_ref:
        p = _run_git(proj, ["diff", base_ref])
        diff_raw = p.stdout if p.returncode == 0 else ""
    elif mode == "root_commit":
        p = _run_git(proj, ["show", "--format=", "HEAD"])
        diff_raw = p.stdout if p.returncode == 0 else ""

    file_hashes: dict[str, str] = {}
    for rel in ctx.get("inputs") or []:
        fpath = proj / rel
        if fpath.is_file():
            try:
                file_hashes[rel] = sha256_file(fpath)
            except OSError:
                file_hashes[rel] = "UNREADABLE"

    payload = {
        "mode": mode,
        "base_ref": base_ref,
        "changed_files": list(ctx.get("changed_files") or []),
        "dependency_files": list(ctx.get("dependency_files") or []),
        "summarized_dependencies": list(ctx.get("summarized_dependencies") or []),
        "diff_raw_sha256": hashlib.sha256(diff_raw.encode("utf-8", errors="replace")).hexdigest(),
        "file_hashes": file_hashes,
        "dependency_summaries": list(ctx.get("dependency_summaries") or []),
    }
    diff_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {
        "repo_head_sha": repo_head_sha,
        "diff_hash": diff_hash,
    }


__all__ = [
    "DEFAULT_DEP_SUMMARY_MAX_CHARS",
    "DEFAULT_DEP_SUMMARY_MODE",
    "DEFAULT_MAX_FILES",
    "DEFAULT_MAX_FILE_BYTES",
    "DEFAULT_MAX_TOTAL_BYTES",
    "GIT_CONTEXT_SCHEMA",
    "collect_git_diff_context",
    "compute_diff_fingerprint",
    "format_dependency_summaries",
]
