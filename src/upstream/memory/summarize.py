"""Local deterministic summarisation.

No model is consulted.  A summary is a compact, stable digest of *structure*:
Python gets AST symbols, Markdown gets headings, JSON gets shape, logs get the
tail.  Identical content always produces an identical summary, which is what
makes the incremental index cache and the hash-based evidence refs honest.
"""
from __future__ import annotations

import ast
import csv
import io
import json
import re
from pathlib import Path
from typing import Any

from . import config as C
from . import redact
from .util import head, join_sorted, truncate

_CODE_FENCE = re.compile(r"```")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_ERROR = re.compile(r"(?i)\b(error|failed|failure|traceback|exception|panic)\b")
_MAX_OUTLINE = 22
_MAX_SYMBOLS = 40


def _text_of(path: Path, size: int) -> tuple[str, bool]:
    """Read at most MAX_INDEX_FILE_BYTES; huge files are head-sampled only."""
    limit = min(size, C.MAX_INDEX_FILE_BYTES)
    with path.open("rb") as fh:
        raw = fh.read(limit)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    return text, size > limit


def summarize_python(text: str) -> dict[str, Any]:
    lines = text.count("\n") + 1
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError) as exc:
        return {
            "summary_type": "python-unparsed",
            "digest": f"unparsed python ({lines} lines): {head(text, 120)}",
            "outline": [],
            "symbols": [],
            "note": f"syntax error: {type(exc).__name__}",
        }

    doc = ast.get_docstring(tree) or ""
    imports: list[str] = []
    classes: list[str] = []
    functions: list[str] = []
    constants: list[str] = []
    symbols: list[str] = []

    for node in tree.body:
        if isinstance(node, ast.Import):
            imports.extend(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.append(node.module.split(".")[0])
        elif isinstance(node, ast.ClassDef):
            bases = [getattr(b, "id", getattr(b, "attr", "")) for b in node.bases]
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            classes.append(f"class {node.name}" + (f"({', '.join(b for b in bases if b)})" if any(bases) else ""))
            symbols.append(node.name)
            symbols.extend(f"{node.name}.{m}" for m in methods[:6])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.args]
            functions.append(f"{node.name}({', '.join(args[:5])})")
            symbols.append(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.isupper():
                    constants.append(target.id)
                elif isinstance(target, ast.Name):
                    symbols.append(target.id)

    digest_bits = []
    if doc:
        digest_bits.append(head(doc, 160))
    digest_bits.append(f"{len(classes)} classes, {len(functions)} functions, {lines} lines")
    if classes:
        digest_bits.append("defines " + join_sorted([c.split("(")[0].replace("class ", "") for c in classes], 6))
    if imports:
        digest_bits.append("imports " + join_sorted(sorted(set(imports)), 6))

    outline: list[str] = []
    if doc:
        outline.append(f'""" {head(doc, 130)} """')
    if constants:
        outline.append("constants: " + join_sorted(constants, 10))
    outline.extend(classes[:_MAX_OUTLINE])
    outline.extend(functions[:_MAX_OUTLINE])

    return {
        "summary_type": "python",
        "digest": truncate(" | ".join(digest_bits), C.MAX_SUMMARY_CHARS),
        "outline": [truncate(x, 200) for x in outline[:_MAX_OUTLINE + 4]],
        "symbols": [s for s in dict.fromkeys(symbols) if s][:_MAX_SYMBOLS],
    }


def summarize_markdown(text: str) -> dict[str, Any]:
    headings: list[str] = []
    first_para = ""
    fences = 0
    for line in text.splitlines():
        stripped = line.strip()
        m = _HEADING.match(stripped)
        if m:
            headings.append(("#" * len(m.group(1))) + " " + m.group(2).strip())
        elif _CODE_FENCE.search(stripped):
            fences += 1
        elif stripped and not first_para and not stripped.startswith(("-", "*", "|", ">")):
            first_para = stripped
    digest = f"{len(headings)} headings"
    if headings:
        digest += ": " + join_sorted([h.lstrip("# ").strip() for h in headings], 5)
    if first_para:
        digest += " | " + head(first_para, 160)
    return {
        "summary_type": "markdown",
        "digest": truncate(digest, C.MAX_SUMMARY_CHARS),
        "outline": [truncate(h, 160) for h in headings[:_MAX_OUTLINE]],
        "symbols": [],
        "note": f"{fences // 2} code fences" if fences else "",
    }


def summarize_text(text: str) -> dict[str, Any]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return {
        "summary_type": "text",
        "digest": truncate(f"{len(lines)} non-empty lines | {head(text, 200)}", C.MAX_SUMMARY_CHARS),
        "outline": [truncate(ln, 160) for ln in lines[:6]],
        "symbols": [],
    }


def summarize_json(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return summarize_text(text)
    shape = _json_shape(payload)
    return {
        "summary_type": "json",
        "digest": truncate(shape, C.MAX_SUMMARY_CHARS),
        "outline": [],
        "symbols": [],
    }


def _json_shape(payload: Any, depth: int = 0) -> str:
    if isinstance(payload, dict):
        keys = list(payload.keys())
        keys_sorted = sorted(keys)
        bits = [f"object({len(keys)} keys): {join_sorted(keys_sorted, 10)}"]
        if "schema" in payload and isinstance(payload["schema"], str):
            bits.insert(0, f"schema={payload['schema']}")
        if depth == 0:
            for k in keys_sorted[:6]:
                v = payload[k]
                if isinstance(v, list):
                    bits.append(f"{k}: list({len(v)})")
                elif isinstance(v, dict):
                    bits.append(f"{k}: object({len(v)})")
        return " | ".join(bits)
    if isinstance(payload, list):
        return f"list({len(payload)})"
    return f"{type(payload).__name__}: {head(str(payload), 80)}"


def summarize_csv(text: str) -> dict[str, Any]:
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error:
        return summarize_text(text)
    if not rows:
        return {"summary_type": "csv", "digest": "empty csv", "outline": [], "symbols": []}
    header = rows[0]
    return {
        "summary_type": "csv",
        "digest": truncate(f"{len(rows) - 1} rows, {len(header)} cols: {join_sorted(header, 8)}", C.MAX_SUMMARY_CHARS),
        "outline": [],
        "symbols": [],
    }


def summarize_log(text: str) -> dict[str, Any]:
    lines = text.splitlines()
    errors = [ln for ln in lines if _ERROR.search(ln)]
    tail = lines[-1].strip() if lines else ""
    return {
        "summary_type": "log",
        "digest": truncate(f"{len(lines)} lines, {len(errors)} error-like | tail: {head(tail, 140)}", C.MAX_SUMMARY_CHARS),
        "outline": [truncate(ln.strip(), 160) for ln in errors[:3]],
        "symbols": [],
    }


def summarize(abs_path: Path, rel: str, kind: str, size: int) -> dict[str, Any]:
    """Return the content-addressed summary payload for one file."""
    if kind == "secret":
        return {
            "summary_type": "excluded",
            "digest": "excluded: secret-bearing filename; content never indexed",
            "outline": [],
            "symbols": [],
            "redaction": {"count": 0, "rules": {}},
            "binary": False,
            "truncated": False,
            "size": size,
        }

    name = abs_path.name
    suffix = abs_path.suffix.lower()
    text, truncated = _text_of(abs_path, size)
    if "\x00" in text[:4096]:
        body: dict[str, Any] = {
            "summary_type": "binary",
            "digest": f"binary {suffix or 'file'} ({size} bytes)",
            "outline": [],
            "symbols": [],
        }
        text = ""
    elif suffix == ".py":
        body = summarize_python(text)
    elif suffix == ".json":
        body = summarize_json(text)
    elif suffix in (".md", ".markdown", ".rst"):
        body = summarize_markdown(text)
    elif suffix == ".csv":
        body = summarize_csv(text)
    elif suffix in (".log", ".jsonl", ".ndjson"):
        body = summarize_log(text)
    else:
        body = summarize_text(text)

    safe_digest, counts1 = redact.redact(body.get("digest", ""), C.MAX_SUMMARY_CHARS)
    safe_outline = []
    for line in body.get("outline", []):
        safe_line, counts_line = redact.redact(line, 220)
        redact.merge_counts(counts1, counts_line)
        safe_outline.append(safe_line)

    payload = {
        "schema": C.SCHEMA_SUMMARY,
        "summary_type": body.get("summary_type", "text"),
        "size": int(size),
        "digest": safe_digest,
        "outline": safe_outline[:_MAX_OUTLINE + 4],
        "symbols": body.get("symbols", [])[:_MAX_SYMBOLS],
        "redaction": redact.summary(counts1),
        "binary": body.get("summary_type") == "binary",
        "truncated": bool(truncated),
        "note": body.get("note", ""),
    }
    if body.get("summary_type") == "excluded":
        payload["redaction"] = {"count": 0, "rules": {}}
    return payload


def summarize_text_for_pack(text: str, path: str) -> dict[str, Any]:
    """Summarise an in-memory string (used by the state.json adapter)."""
    text = truncate(text, C.MAX_SUMMARY_CHARS * 4)
    if path.lower().endswith(".json"):
        body = summarize_json(text)
    elif path.lower().endswith((".md", ".txt")) or path.endswith("memory"):
        body = summarize_markdown(text) if path.lower().endswith(".md") else summarize_text(text)
    else:
        body = summarize_python(text) if path.lower().endswith(".py") else summarize_text(text)
    safe, counts = redact.redact(body.get("digest", ""), C.MAX_SUMMARY_CHARS)
    return {
        "schema": C.SCHEMA_SUMMARY,
        "summary_type": body.get("summary_type", "text"),
        "size": len(text),
        "digest": safe,
        "outline": [redact.redact(x, 220)[0] for x in body.get("outline", [])[:10]],
        "symbols": body.get("symbols", [])[:20],
        "redaction": redact.summary(counts),
        "binary": False,
        "truncated": False,
    }


def summary_id(content_sha: str, kind: str) -> str:
    from .util import sha256_text

    return sha256_text(f"{kind}:{content_sha}")
