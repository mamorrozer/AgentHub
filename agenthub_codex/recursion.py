"""Recursion prevention for Codex workers.

Three independent layers, because any single one is bypassable:

1. **Marker** - every launch increments ``AGENTHUB_WORKER_DEPTH`` and appends
   the client id to ``AGENTHUB_WORKER_ANCESTRY``.  A Codex worker is allowed at
   depth 1; a Codex worker inside a Codex worker is refused.
2. **Structural isolation** - the launched client is started with
   ``-c mcp_servers={}`` plus apps/plugins disabled, so it cannot see the
   AgentHub dispatch tools at all.  Instruction-level "please do not recurse"
   is not treated as a control.
3. **Prompt advisory** - a prompt that explicitly asks to spawn another worker
   is flagged in the client report, so a human sees it even if layers 1-2 hold.

The marker alone cannot be trusted either: a hostile prompt can ask the model to
run ``codex`` via the shell tool.  Structural isolation removes the dispatcher
from the tool list; the shell path is additionally constrained by the sandbox
(``workspace-write``, no network by default) and never gets credentials.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import RecursionRefused

DEPTH_ENV = "AGENTHUB_WORKER_DEPTH"
ANCESTRY_ENV = "AGENTHUB_WORKER_ANCESTRY"
MAX_DEPTH_DEFAULT = 1

_ISOLATION_OVERRIDES = (
    ("mcp_servers", "{}"),
    ("features.apps", "false"),
    ("features.plugins", "false"),
    ("web_search", '"disabled"'),
)

_RECURSION_PHRASES = re.compile(
    r"(?i)(spawn\s+(another|a)\s+worker|start\s+codex|launch\s+codex|"
    r"dispatch\s+to\s+(codex|worker)|递归|再启动\s*codex|调用\s*agenthub)"
)


@dataclass
class RecursionDecision:
    ok: bool
    depth: int
    reasons: list[str] = field(default_factory=list)
    detail: str | None = None
    prompt_flags: list[str] = field(default_factory=list)

    def require(self):
        if not self.ok:
            raise RecursionRefused(self.reasons[0] if self.reasons else "RECURSIVE_WORKER_REFUSED",
                                  self.detail, evidence=self.to_dict())
        return self

    def to_dict(self):
        return {
            "ok": bool(self.ok),
            "depth": self.depth,
            "max_depth": MAX_DEPTH_DEFAULT,
            "reasons": list(self.reasons),
            "detail": self.detail,
            "prompt_flags": list(self.prompt_flags),
        }


def _parse_depth(env):
    raw = env.get(DEPTH_ENV)
    if raw in (None, ""):
        return 0, None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0, "RECURSION_MARKER_INVALID"
    if value < 0:
        return 0, "RECURSION_MARKER_INVALID"
    return value, None


def _ancestry(env):
    raw = str(env.get(ANCESTRY_ENV) or "")
    return [part for part in re.split(r"[,>\s]+", raw) if part]


def check(env, client="codex", *, max_depth=MAX_DEPTH_DEFAULT, prompt=None):
    """Decide whether this process may launch another Codex worker."""
    env = dict(env or {})
    depth, marker_error = _parse_depth(env)
    reasons = []
    if marker_error:
        reasons.append(marker_error)
    if depth >= max_depth:
        reasons.append("RECURSIVE_WORKER_REFUSED")
    if client in _ancestry(env):
        reasons.append("RECURSIVE_SAME_CLIENT")
    detail = None
    if "RECURSIVE_SAME_CLIENT" in reasons:
        detail = "a %s worker is already in the launch ancestry" % client
    elif "RECURSIVE_WORKER_REFUSED" in reasons:
        detail = "worker depth %d reached the limit of %d" % (depth, max_depth)
    flags = []
    if isinstance(prompt, str) and prompt:
        flags = sorted({match.group(0).lower() for match in _RECURSION_PHRASES.finditer(prompt)})
    return RecursionDecision(not reasons, depth, reasons, detail, flags)


def child_env(env, client="codex", *, max_depth=MAX_DEPTH_DEFAULT):
    """Environment handed to the launched client (depth already incremented)."""
    env = dict(env or {})
    decision = check(env, client, max_depth=max_depth)
    decision.require()
    depth, _ = _parse_depth(env)
    ancestry = _ancestry(env) + [client]
    env[DEPTH_ENV] = str(depth + 1)
    env[ANCESTRY_ENV] = ",".join(ancestry)
    env["AGENTHUB_CODEX_WORKER"] = "1"
    # Allowlists in the worker environment builder are explicit; these three
    # names must therefore also be present there when the adapter builds env.
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def isolation_overrides():
    """``-c`` pairs that remove the dispatcher from the client's tool surface."""
    return [list(pair) for pair in _ISOLATION_OVERRIDES]


def isolation_argv_pairs():
    """Flat argv fragment: ``-c key=value -c key=value ...``."""
    argv = []
    for key, value in _ISOLATION_OVERRIDES:
        argv += ["-c", "%s=%s" % (key, value)]
    return argv


def assert_isolated(argv):
    """Verify a built argv actually carries the structural isolation."""
    text = [str(item) for item in argv or []]
    pairs = []
    for index, item in enumerate(text[:-1]):
        if item == "-c":
            pairs.append(text[index + 1])
    joined = " ".join(pairs)
    missing = []
    for key, value in _ISOLATION_OVERRIDES:
        if "%s=%s" % (key, value) not in joined:
            missing.append(key)
    if missing:
        raise RecursionRefused("RECURSION_ISOLATION_MISSING",
                               "launch argv lacks isolation for: %s" % ", ".join(missing),
                               evidence={"missing": missing})
    return True
