"""Code artifact path contract for Token-Saver / AgentHub leaves.

RC1.2 rule: a code task must declare a real code path.  Markdown (or any
document-only path) can accompany code, but it can never be the sole
deliverable of an implementation, repair or test-authoring task.

The module is pure stdlib and path-string based; it does not touch the
filesystem except in the optional ``artifact_exists`` helper.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, List, Sequence, Tuple

CODE_ROLES = {
    "implement",
    "repair",
    "code",
    "complex_coding",
    "simple_implementation",
    "test_authoring",
    "test",
    "tests",
}

CODE_EXTENSIONS = {
    ".py", ".pyi", ".ipynb", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh",
    ".cs", ".java", ".kt", ".kts", ".go", ".rs", ".rb", ".php",
    ".swift", ".m", ".mm", ".scala", ".dart", ".lua", ".ex", ".exs", ".erl",
    ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd", ".sql",
    ".html", ".htm", ".css", ".scss", ".sass", ".less", ".vue", ".svelte",
    ".r", ".jl", ".f", ".f90", ".for", ".asm", ".s", ".v", ".sv", ".vhd",
}

DOC_ONLY_EXTENSIONS = {
    ".md", ".markdown", ".rst", ".txt", ".doc", ".docx", ".pdf",
    ".ppt", ".pptx", ".xls", ".xlsx", ".csv",
}


def is_code_role(role: Any) -> bool:
    return str(role or "").strip().lower() in CODE_ROLES


def is_code_artifact(path: Any) -> bool:
    text = str(path or "").strip().replace("\\", "/")
    if not text:
        return False
    suffix = PurePosixPath(text).suffix.lower()
    return suffix in CODE_EXTENSIONS


def is_doc_only_artifact(path: Any) -> bool:
    text = str(path or "").strip().replace("\\", "/")
    if not text:
        return False
    suffix = PurePosixPath(text).suffix.lower()
    return suffix in DOC_ONLY_EXTENSIONS


def validate_expected_artifacts(
    role: Any,
    artifacts: Sequence[Any],
    owned_paths: Iterable[Any] = (),
) -> List[str]:
    """Validate a leaf's expected artifacts and return the normalized list.

    For code roles at least one declared (or owned) path must be code.  A
    document-only declaration raises ``CODE_ARTIFACT_REQUIRED``.  Non-code
    roles are returned unchanged so review/report tasks can still deliver
    Markdown.
    """
    declared = [str(a).strip() for a in (artifacts or []) if str(a).strip()]
    owned = [str(a).strip() for a in (owned_paths or []) if str(a).strip()]
    if not is_code_role(role):
        return declared
    candidates = declared or owned
    if not candidates:
        raise ValueError(
            "ARTIFACT_CONTRACT_REQUIRED: role=%s must declare at least one code path" % role
        )
    code = [p for p in candidates if is_code_artifact(p)]
    if not code:
        raise ValueError(
            "CODE_ARTIFACT_REQUIRED: role=%s cannot deliver markdown/document only (%s)"
            % (role, ", ".join(candidates[:4]))
        )
    return declared


def result_has_code_evidence(
    role: Any,
    expected_artifacts: Sequence[Any],
    reported_files: Sequence[Any],
    project_root: Any = None,
) -> Tuple[bool, str]:
    """Check a completed code task actually reported a code artifact.

    A reported path counts if it is code, or if it matches a declared code
    artifact that exists on disk.  Document-only results are a contract
    violation even when the worker says COMPLETED.
    """
    if not is_code_role(role):
        return True, ""
    expected_code = [str(p) for p in (expected_artifacts or []) if is_code_artifact(p)]
    reported = [str(p) for p in (reported_files or []) if str(p).strip()]
    if any(is_code_artifact(p) for p in reported):
        return True, ""
    if project_root:
        root = Path(project_root)
        for rel in expected_code:
            try:
                if (root / rel.replace("/", os.sep)).is_file():
                    return True, ""
            except OSError:
                continue
    doc_only = [p for p in reported if is_doc_only_artifact(p)]
    if doc_only:
        return False, ("ARTIFACT_CONTRACT_VIOLATION: code role %s delivered document only: %s"
                       % (role, ", ".join(doc_only[:4])))
    return False, ("ARTIFACT_CONTRACT_VIOLATION: code role %s reported no code artifact (expected %s)"
                   % (role, ", ".join(expected_code[:4]) or "a code path"))


def artifact_exists(project_root: Any, rel_path: Any) -> bool:
    """Return True when a declared relative artifact exists under the project."""
    try:
        root = Path(project_root)
        return (root / str(rel_path).replace("/", os.sep)).is_file()
    except OSError:
        return False
