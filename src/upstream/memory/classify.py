"""Deterministic file classification: src / test / docs / requirement / config / artifact.

Classification is path- and extension-based only, so the same tree always yields
the same index.  Ordering matters: secrets outrank tests, tests outrank docs, and
generated run evidence outranks configuration.
"""
from __future__ import annotations

from pathlib import Path

from . import config as C

SRC_EXTS = {
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".c", ".h", ".cc", ".cpp", ".hpp",
    ".cs", ".java", ".kt", ".go", ".rs", ".rb", ".php", ".swift", ".m", ".mm", ".lua", ".sql",
    ".sh", ".bash", ".ps1", ".psm1", ".cmd", ".bat", ".vue", ".svelte", ".dart", ".scala", ".r",
}
DOC_EXTS = {".md", ".markdown", ".rst", ".txt", ".adoc", ".org"}
CONFIG_EXTS = {".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".properties", ".xml", ".lock"}
LOG_EXTS = {".log", ".jsonl", ".ndjson"}
REQ_NAMES = {
    "goal.md", "contract.md", "requirements.json", "requirements.md", "requirement.md", "prd.md",
    "spec.md", "acceptance.md", "task.md", "brief.md", "readme_task.md",
}
ARTIFACT_SEGMENTS = {
    "results", "runs", "artifacts", "deliverables", "evidence", "out", "output", "outputs",
    "dist", "build", "reports", "logs", "tmp", "cache", "coverage", "screenshots", "snapshots",
}
CONFIG_NAMES = {
    "manifest.json", "package.json", "pyproject.toml", "setup.cfg", "tsconfig.json",
    "sha256sums.txt", "makefile", "dockerfile", "docker-compose.yml", "config.example.json",
    "baseline_registry.json", "requirements.txt", "requirements.lock", "requirements-dev.txt",
    ".gitignore", ".editorconfig",
}
TEST_DIR_SEGMENTS = {"test", "tests", "spec", "specs", "__tests__", "testing"}


def is_secret_name(name: str) -> bool:
    low = (name or "").lower()
    if low in C.SECRET_NAME_PATTERNS:
        return True
    if low.startswith(".env.") or low.startswith("env."):
        return True
    if low.endswith(tuple(s.lower() for s in C.SECRET_SUFFIXES)):
        return True
    if low.startswith("id_rsa") or low.startswith("id_ed25519"):
        return True
    return False


def classify(rel_path: str | Path, size: int = 0, is_dir: bool = False) -> str:
    """Return one of: secret, test, requirement, artifact, docs, config, src, other."""
    rel = str(rel_path).replace("\\", "/").strip("/")
    name = rel.rsplit("/", 1)[-1]
    low = name.lower()
    suffix = Path(name).suffix.lower()
    segments = [s.lower() for s in rel.split("/")[:-1]]

    if is_secret_name(name):
        return "secret"
    if is_dir:
        return "other"

    if low in REQ_NAMES:
        return "requirement"
    if "requirements" in segments or ("inputs" in segments and suffix in {".json", ".md"}):
        return "requirement"
    # generated run output outranks filename heuristics: results/test_stdout.log
    # is evidence, not a test module.
    if any(seg in ARTIFACT_SEGMENTS for seg in segments) or suffix in LOG_EXTS:
        return "artifact"
    if low.startswith("test_") or low.endswith(("_test.py", "_test.go", "_test.rs")) \
            or ".test." in low or ".spec." in low or low == "conftest.py":
        return "test"
    if any(seg in TEST_DIR_SEGMENTS for seg in segments):
        return "test"
    if low in CONFIG_NAMES:
        return "config"
    if suffix in DOC_EXTS or any(seg in {"docs", "doc", "documentation", "manual"} for seg in segments):
        return "docs"
    if suffix in {".toml", ".ini", ".cfg", ".conf", ".properties", ".xml", ".lock"}:
        return "config"
    if suffix in SRC_EXTS:
        return "src"
    if suffix in CONFIG_EXTS:
        return "config"
    return "other"


def is_binary_suffix(name: str) -> bool:
    return Path(name).suffix.lower() in set(C.EXCLUDED_SUFFIXES)


def looks_binary(sample: bytes) -> bool:
    if not sample:
        return False
    if b"\x00" in sample:
        return True
    control = sum(1 for b in sample if b < 9 or (13 < b < 32))
    return control / max(1, len(sample)) > 0.25
