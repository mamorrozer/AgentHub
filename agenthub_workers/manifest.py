"""Input staging and independent output artifact verification."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .ids import IdentityError
from .storage import sha256_file, write_json_exclusive

MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_ARTIFACT_BYTES = 4 * 1024 * 1024
_ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_SENSITIVE = re.compile(
    r"(?i)(^|[/_.-])(auth|credentials?|cookies?|tokens?|secrets?|passwords?|"
    r"private[_-]?key|id_rsa|id_ed25519|\.env)([/_.-]|$)"
)


class ManifestError(ValueError):
    pass


def _regular_file(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        return False
    return True


def _no_link_components(path, root):
    path = Path(path)
    root = Path(root).resolve()
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise ManifestError("path cannot be resolved") from exc
    if not resolved.is_relative_to(root):
        raise ManifestError("artifact escapes the run output directory")
    current = path
    while True:
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise ManifestError("links are not accepted")
        if current == root or current.parent == current:
            break
        current = current.parent
    return resolved


def _safe_relpath(raw: object) -> str | None:
    text = str(raw or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/") or ":" in text:
        return None
    parts = [p for p in text.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return None
    normalized = "/".join(parts)
    if not _ARTIFACT_NAME.fullmatch(normalized):
        return None
    return normalized


def _sensitive(path):
    text = str(path).replace("\\", "/")
    return bool(_SENSITIVE.search(text))


def stage_inputs(run_root, inputs):
    """Copy approved inputs into an attempt-local immutable directory."""
    run_root = Path(run_root)
    input_dir = run_root / "inputs"
    input_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for index, item in enumerate(inputs):
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict):
            raise ManifestError("each input must be an object or path string")
        source = Path(str(item.get("path") or ""))
        if _sensitive(source):
            raise ManifestError("SENSITIVE_INPUT_REFUSED")
        if not _regular_file(source):
            raise ManifestError("input is missing or not a regular file: %s" % source)
        size = source.stat().st_size
        if size > MAX_INPUT_BYTES:
            raise ManifestError("input exceeds the 32 MiB staging limit")
        target = input_dir / ("%03d_%s" % (index, source.name))
        if target.exists() or target.is_symlink():
            raise ManifestError("duplicate staged input name")
        shutil.copyfile(source, target)
        digest = sha256_file(target)
        expected = item.get("sha256")
        if expected is not None:
            if not isinstance(expected, str) or len(expected) != 64:
                raise ManifestError("input sha256 must be 64 hex characters")
            if digest.lower() != expected.lower():
                raise ManifestError("INPUT_HASH_MISMATCH")
        source_rel = _safe_relpath(item.get("source_relpath")) or source.name
        manifest.append({
            "path": target.relative_to(run_root).as_posix(),
            "sha256": digest,
            "bytes": target.stat().st_size,
            "source_name": source.name,
            "source_relpath": source_rel,
        })
    return manifest


def normalize_expected_artifacts(items):
    normalized = []
    seen = set()
    for item in items:
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict):
            raise ManifestError("expected artifact must be an object or path string")
        relative = item.get("path")
        if not isinstance(relative, str) or not _ARTIFACT_NAME.fullmatch(relative):
            raise ManifestError("artifact path must be a relative POSIX path")
        if "\\" in relative or ".." in Path(relative).parts or ":" in relative:
            raise ManifestError("artifact path must not escape outputs")
        if relative in seen:
            raise ManifestError("duplicate expected artifact")
        seen.add(relative)
        entry = {
            "path": relative,
            "required": bool(item.get("required", True)),
            "sha256": item.get("sha256"),
            "schema": item.get("schema"),
        }
        if entry["sha256"] is not None:
            value = entry["sha256"]
            if not isinstance(value, str) or len(value) != 64:
                raise ManifestError("artifact sha256 must be 64 hex characters")
        normalized.append(entry)
    if not normalized:
        raise ManifestError("at least one expected artifact is required")
    return normalized


def _artifact_file(run_root, relative):
    output_dir = (Path(run_root) / "outputs").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    candidate = output_dir / relative
    resolved = _no_link_components(candidate, output_dir)
    if not resolved.is_file():
        raise ManifestError("artifact missing")
    size = resolved.stat().st_size
    if size > MAX_ARTIFACT_BYTES:
        raise ManifestError("artifact exceeds the 4 MiB verification limit")
    return resolved


def collect_artifacts(run_root, expected, task):
    """Read and hash files. Client self-report is never consulted here."""
    records = []
    all_ok = True
    for entry in expected:
        relative = entry["path"]
        record = {
            "path": relative, "required": entry["required"],
            "present": False, "sha256": None, "bytes": None,
            "hash_match": None, "schema": entry.get("schema"),
            "schema_match": None, "verified": False, "reason": None,
        }
        try:
            file_path = _artifact_file(run_root, relative)
        except ManifestError as exc:
            reason = "ARTIFACT_UNSAFE_PATH" if "link" in str(exc) or "escape" in str(exc) else "ARTIFACT_MISSING"
            record["reason"] = reason
            if entry["required"]:
                all_ok = False
            records.append(record)
            continue
        record["present"] = True
        record["bytes"] = file_path.stat().st_size
        record["sha256"] = sha256_file(file_path)
        if entry["sha256"] is not None:
            record["hash_match"] = record["sha256"].lower() == entry["sha256"].lower()
            if not record["hash_match"]:
                record["reason"] = "ARTIFACT_HASH_MISMATCH"
                if entry["required"]:
                    all_ok = False
                records.append(record)
                continue
        if entry.get("schema") is not None:
            try:
                with file_path.open("r", encoding="utf-8") as stream:
                    document = json.load(stream)
                if not isinstance(document, dict):
                    raise ValueError("artifact JSON must be an object")
                if document.get("schema") != entry["schema"]:
                    raise ValueError("artifact schema mismatch")
                if document.get("task_id") != task["task_id"]:
                    raise ValueError("artifact task_id mismatch")
                if document.get("run_id") != task["run_id"]:
                    raise ValueError("artifact run_id mismatch")
                record["schema_match"] = True
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                record["schema_match"] = False
                record["reason"] = "ARTIFACT_SCHEMA_INVALID"
                record["schema_detail"] = str(exc)
                if entry["required"]:
                    all_ok = False
                records.append(record)
                continue
        record["verified"] = True
        records.append(record)
    return {"artifacts": records, "verified": all_ok}


def write_artifact_manifest(run_root, task, result):
    path = Path(run_root) / "artifacts.json"
    if path.exists():
        return path
    payload = {
        "schema": "agenthub.worker-artifacts/1",
        "task_id": task["task_id"],
        "plan_id": task["plan_id"],
        "step_id": task["step_id"],
        "run_id": task["run_id"],
        "attempt_id": task["attempt_id"],
        "verified": result["verified"],
        "artifacts": result["artifacts"],
        "test_only": not bool(task.get("real_mode")),
    }
    write_json_exclusive(path, payload)
    return path
