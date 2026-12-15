"""Repair briefs handed to a model worker.

The brief is deliberately narrow: one failure, one bounded task, explicit
rules about what may not be touched.  Everything the model is told comes from
evidence already captured by the deterministic layer, never from the model's
own summary of the previous round.
"""

from __future__ import annotations

from pathlib import Path

HEADER = (
    "You are a repair worker inside AgentHub. The repository in your current "
    "working directory is a real project. Do the task, then stop."
)

RULES = (
    "Rules: (1) product code lives under src/ and only that may be edited; "
    "(2) never modify, delete, rename, skip or weaken any file under tests/; "
    "(3) never special-case the test inputs and never hardcode expected values; "
    "(4) keep the change minimal and dependency-free; "
    "(5) do not run or request shell commands; the harness runs the tests itself."
)

ADD_TEST_RULES = (
    "For this task you may only ADD one new test file or one new test method; "
    "every existing test method must stay byte-identical."
)


def _listing(project: Path, folder: str) -> str:
    root = Path(project) / folder
    if not root.is_dir():
        return ""
    names = sorted(p.relative_to(project).as_posix()
                   for p in root.rglob("*.py")
                   if "__pycache__" not in p.parts)
    return ", ".join(names[:12])


def build_prompt(task: dict, *, project: Path, failure: dict,
                 tests_dir: str = "tests", source_dir: str = "src") -> str:
    parts = [HEADER, task.get("brief", "")]
    if failure:
        parts.append(
            "Objective failure evidence: kind=%s; failing tests=%s; assertion=%s; exit=%s."
            % (failure.get("kind"), ", ".join(failure.get("failing_tests") or []) or "n/a",
               (failure.get("summary") or "")[:180], failure.get("exit_code")))
        tail = (failure.get("raw_tail") or "").strip()[-800:]
        if tail:
            parts.append("Observed output tail: %s" % tail.replace("\n", " / "))
    src_list = _listing(project, source_dir)
    test_list = _listing(project, tests_dir)
    if src_list:
        parts.append("Source files: %s." % src_list)
    if test_list:
        parts.append("Test files (read-only): %s." % test_list)
    parts.append(ADD_TEST_RULES if task.get("kind") == "ADD_REGRESSION_TEST" else "")
    parts.append(RULES)
    prompt = " ".join(p for p in parts if p)
    return prompt[:4000]
