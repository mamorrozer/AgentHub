"""H01 - one authoritative authorization decision for every model send path.

The quota ledger answers *how many calls are left*.  This module answers the
question that must be settled **before** a reservation is attempted:

* is this project explicitly allowed to use an online worker at all?
* is the selected client enabled for this project, globally permitted, and
  actually usable (installed, authenticated, subscribed, verified)?
* is a model (and, when required, a reasoning tier) explicitly named?
* does the client have the capability the task needs?

All entry points (CLI, MCP, Panel, Controller, Repair, Workflow, Token-Saver)
must call :func:`authorize` and use its result.  Budget transactions remain in
:mod:`personal.quota` / :class:`engineering_ops.budget_policy.Gateway`; this
module deliberately does not create a second ledger.  It calls the existing
Gateway when ``acquire=True`` and returns the reservation unchanged.

Fail-closed rules encoded here:

* an unknown project never inherits another project's online authorization;
* a global forbid (``token_saver/config.json`` ``security.forbid_codex`` by
  default, or ``config/authority_policy.json``) wins over every project block;
* a missing model never falls back to ``catalog[0]``;
* a missing reasoning tier is denied when the project requires one;
* a missing executable / unverified client / unknown subscription is denied;
* a denied request never reaches the quota reservation path;
* a request that needs code generation is never silently downgraded to Local.

Local (``local`` and its aliases) is the only zero-model client.  It remains
available for any project because it sends nothing, but it only passes a
capability check when the task does not need online-only capabilities such as
``code``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable
from personal import runtime as _runtime

SCHEMA = "agenthub.authority.decision/1"
PRIORITY_SCHEMA = "agenthub.authority.policy/1"

_ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = _ROOT / "config" / "authority_policy.json"

ENTRYPOINTS = (
    "cli", "mcp", "panel", "repair", "workflow",
    "controller", "worker", "antigravity", "token_saver",
)

ONLINE_CLIENTS = {
    "antigravity", "codex", "deepseek", "doubao", "workbuddy", "opencode",
}
LOCAL_CLIENTS = {
    "local", "local-only", "local_deterministic", "localdeterministic",
}

# Policy blocks use family names; quota uses launch-specific ids.
POLICY_CLIENT = {
    "antigravity": "antigravity",
    "antigravity-cli": "antigravity",
    "antigravity-cli-test": "antigravity",
    "antigravity-local": "antigravity",
    "antigravity-local-claude": "antigravity",
    "codex": "codex",
    "codex-deep": "codex",
    "deepseek": "deepseek",
    "deepseek-cli": "deepseek",
    "doubao": "doubao",
    "workbuddy": "workbuddy",
    "opencode": "opencode",
    "local": "local",
}

CLIENT_CAPABILITIES = {
    "codex": ("text", "code", "file_write", "run", "review"),
    "deepseek": ("text", "code", "file_write", "run", "review"),
    "doubao": ("text", "code", "file_write", "run"),
    "workbuddy": ("text", "code", "file_write", "gui"),
    "opencode": ("text", "code", "file_write", "run"),
    "antigravity": ("text", "code", "file_write", "run", "review", "plan"),
    # Local may run deterministic review checks, but has no code-generation
    # capability; implement/repair remain denied by ROLE_CAPABILITIES.
    "local": ("text", "file_write", "run", "review", "deterministic"),
}

ROLE_CAPABILITIES = {
    "code": ("code",),
    "simple_implementation": ("code",),
    "implement": ("code",),
    "complex_coding": ("code",),
    "repair": ("code",),
    "architect": ("code", "review"),
    "review": ("review",),
    "independent_review": ("review",),
    "verify": ("run",),
    "test": ("run",),
    "tests": ("run",),
    "test_authoring": ("code",),
    "requirements": ("text",),
    "plan": ("text", "plan"),
    "execute": ("text",),
}

DEFAULT_GLOBAL_POLICY = {
    "schema": PRIORITY_SCHEMA,
    "global_forbid_clients": ["codex"],
    "require_explicit_project_for_online": True,
    "require_model_for_online": True,
    "require_auth_for_online": True,
    "require_subscription_for_online": True,
    "require_runtime_verified": True,
    "require_billing_source": False,
    "allow_local_for_unknown_projects": True,
    "source": "built-in fail-closed default",
}


# ---------------------------------------------------------------------------
# small readers
# ---------------------------------------------------------------------------

def _root(root=None) -> Path:
    return Path(root).resolve() if root else _ROOT


def _read_json(path: Path) -> dict:
    try:
        body = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def _family(client: Any) -> str:
    text = str(client or "").strip().lower()
    if text in LOCAL_CLIENTS:
        return "local"
    for key in ("deepseek", "codex", "doubao", "workbuddy", "opencode", "antigravity"):
        if text == key or text.startswith(key + "-") or text.startswith(key + "_"):
            return key
    return text


def _policy_key(client: Any) -> str:
    return POLICY_CLIENT.get(str(client or "").strip().lower(), _family(client))


def _as_tuple(value: Any) -> tuple:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple, set)):
        return tuple(str(item) for item in value)
    return ()


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in {"1", "true", "yes", "on", "enabled", "available"}:
        return True
    if text in {"0", "false", "no", "off", "disabled", "unavailable"}:
        return False
    return default


def _normal_subscription(value: Any) -> str:
    text = str(value or "").strip().lower().replace("-", "_")
    if text in {"available", "active", "valid", "paid", "personal_account",
                "subscription", "subscribed", "verified"}:
        return "available"
    if text in {"unavailable", "expired", "closed", "invalid", "none",
                "not_subscribed", "no_subscription"}:
        return "unavailable"
    return "unknown"


def _normal_auth(value: Any) -> str:
    text = str(value or "").strip().lower().replace("-", "_")
    if text in {"logged_in", "loggedin", "authenticated", "ready", "ok"}:
        return "ready"
    if text in {"not_logged_in", "unauthenticated", "missing", "expired",
                "logged_out", "anonymous"}:
        return "missing"
    return "unknown"


# ---------------------------------------------------------------------------
# policy loading
# ---------------------------------------------------------------------------

def load_global_policy(root=None, override: dict | None = None) -> dict:
    """Return the one global policy.

    ``config/authority_policy.json`` is the forward-looking source.  Until it
    exists, the Token-Saver security switch is treated as the global forbid
    because that was the only place that already encoded an owner decision.
    The legacy switch defaults to ``forbid_codex=True`` when the file is
    missing, so a partial installation fails closed.
    """
    merged = dict(DEFAULT_GLOBAL_POLICY)
    base = _root(root)

    policy_path = POLICY_PATH if base == _ROOT else base / "config" / "authority_policy.json"
    policy = _read_json(policy_path)
    if policy:
        for key, value in policy.items():
            merged[key] = value
        merged["source"] = "config/authority_policy.json"
    else:
        token = _read_json(base / "token_saver" / "config.json")
        security = token.get("security") if isinstance(token.get("security"), dict) else {}
        forbid: list[str] = []
        if _bool(security.get("forbid_codex"), True):
            forbid.append("codex")
        if _bool(security.get("allow_claude"), True) is False:
            forbid.append("claude")
        merged["global_forbid_clients"] = forbid
        merged["source"] = "token_saver/config.json:security"

    if override:
        for key, value in override.items():
            merged[key] = value
        merged["source"] = str(override.get("source") or "test-override")
    merged["global_forbid_clients"] = [
        str(item).strip().lower()
        for item in _as_tuple(merged.get("global_forbid_clients"))
        if str(item).strip()
    ]
    origins = merged.get("origin_forbid_clients")
    merged["origin_forbid_clients"] = {
        str(origin).strip().lower(): [str(item).strip().lower()
                                     for item in _as_tuple(clients)
                                     if str(item).strip()]
        for origin, clients in (origins.items() if isinstance(origins, dict) else [])
    }
    return merged


def _match_project_block(document: dict, project: Path) -> tuple[str | None, dict | None]:
    projects = document.get("projects")
    if not isinstance(projects, dict):
        return None, None
    target = str(project).lower()
    names = {
        project.name,
        project.name.lower(),
    }
    for name in list(names):
        block = projects.get(name) if name else None
        if isinstance(block, dict):
            declared_id = str(block.get("project_id") or "").strip().lower()
            if not declared_id or declared_id == target:
                return name, block
    # A project may have been initialised under a hashed key; its project_id
    # is the only stable explicit link.  Never match on "default_project"
    # alone: that is exactly how an unknown project inherited another
    # project's online authorization in RC1.1.
    for key, block in projects.items():
        if not isinstance(block, dict):
            continue
        project_id = str(block.get("project_id") or "").strip().lower()
        if project_id and project_id == target:
            return str(key), block
    return None, None


def load_project_policy(project, root=None) -> dict:
    """Load explicit project authorization without default-project fallback.

    Precedence:
      1. ``<project>/.agenthub_personal/worker_policy.json`` (owner opt-in),
      2. ``<root>/config/worker_policy.json`` exact project block,
      3. ``<root>/config/external_workers/projects.json`` exact block.

    A present project-level file with no matching block is a *broken* explicit
    policy, not a reason to fall back to the default project.  Only a project
    with no explicit block anywhere is "unknown".
    """
    project_dir = Path(project).resolve()
    base = _root(root)
    layers: list[dict] = []

    local_path = project_dir / ".agenthub_personal" / "worker_policy.json"
    if local_path.is_file():
        document = _read_json(local_path)
        key, block = _match_project_block(document, project_dir)
        if block is None:
            return {
                "known": False, "explicit": True, "key": None, "block": {},
                "defaults": {}, "layers": [], "document": document,
                "source": str(local_path),
                "code": "PROJECT_POLICY_BROKEN",
                "reason": "project policy exists but has no block for this project",
            }
        return {
            "known": True, "explicit": True, "key": key, "block": block,
            "defaults": document.get("defaults") if isinstance(document.get("defaults"), dict) else {},
            "layers": [{"source": str(local_path), "document": document, "block": block, "key": key}],
            "document": document, "source": str(local_path),
        }

    for path in (base / "config" / "worker_policy.json",
                 base / "config" / "external_workers" / "projects.json"):
        if not path.is_file():
            continue
        document = _read_json(path)
        key, block = _match_project_block(document, project_dir)
        if block is not None:
            layers.append({"source": str(path), "document": document,
                           "block": block, "key": key,
                           "defaults": document.get("defaults")
                           if isinstance(document.get("defaults"), dict) else {}})

    if not layers:
        try:
            from agenthub_workers import trust_policy
            inherited = trust_policy.inherited_project_policy(project_dir)
            if isinstance(inherited, dict):
                return inherited
        except Exception:
            pass
        return {
            "known": False, "explicit": False, "key": None, "block": {},
            "defaults": {}, "layers": [], "document": {},
            "source": None,
            "code": "PROJECT_NOT_AUTHORIZED",
            "reason": "project is not declared in any worker policy",
        }

    # Higher-precedence layer first; a project-level file never reaches here.
    primary = layers[0]
    defaults: dict = {}
    for layer in reversed(layers):
        for client, cfg in (layer.get("defaults") or {}).items():
            if isinstance(cfg, dict):
                defaults.setdefault(client, {}).update(cfg)
    return {
        "known": True, "explicit": True, "key": primary["key"],
        "block": primary["block"], "defaults": defaults,
        "layers": layers, "document": primary["document"],
        "source": primary["source"],
    }


def _client_config(policy: dict, client: str) -> tuple[dict, list[dict]]:
    """Merge the highest-priority client block, then enforce all declarations.

    Scalar fields (``subscription_status``, ``verified``) may be overridden by
    the higher-priority document, but an explicit ``enabled`` in *any* layer is
    an additional constraint: false anywhere means false everywhere.  This
    prevents ``projects.json`` from re-enabling Codex after the newer
    ``worker_policy.json`` disabled it.
    """
    key = _policy_key(client)
    cfg: dict = {}
    declared: list[dict] = []
    for index, layer in enumerate(policy.get("layers") or []):
        block = layer.get("block") if isinstance(layer.get("block"), dict) else {}
        defaults = layer.get("defaults") if isinstance(layer.get("defaults"), dict) else {}
        merged_layer: dict = {}
        if isinstance(defaults.get(key), dict):
            merged_layer.update(defaults[key])
        if isinstance(block.get(key), dict):
            merged_layer.update(block[key])
        if not merged_layer:
            continue
        declared.append({"source": layer.get("source"), "config": dict(merged_layer)})
        for name, value in merged_layer.items():
            if index == 0:
                cfg[name] = value
            elif name == "enabled":
                cfg[name] = bool(_bool(cfg.get(name), True) and _bool(value, True))
            elif name not in cfg:
                cfg[name] = value
    return cfg, declared


# ---------------------------------------------------------------------------
# capability / runtime facts
# ---------------------------------------------------------------------------

def _discovery_record(root: Path, client: str, runtime: dict | None,
                      discovery: dict | None = None) -> dict:
    family = _family(client)
    record: dict = {}
    runtime_discovery = _runtime.data_root() / "clients" / "evidence" / "discovery.json"
    source_discovery = root / "config" / "external_workers" / "discovery.json"
    document = discovery if isinstance(discovery, dict) else _read_json(
        runtime_discovery if runtime_discovery.is_file() else source_discovery)
    clients = document.get("clients") if isinstance(document.get("clients"), dict) else {}
    if isinstance(clients.get(family), dict):
        record.update(clients[family])
    if isinstance(runtime, dict):
        record.update(runtime)
    return record


def _auth_status(record: dict, cfg: dict) -> str:
    for value in (record.get("auth_status"),
                  (record.get("auth") or {}).get("auth_status") if isinstance(record.get("auth"), dict) else None,
                  (record.get("auth") or {}).get("status") if isinstance(record.get("auth"), dict) else None,
                  cfg.get("auth_status")):
        status = _normal_auth(value)
        if status != "unknown":
            return status
    return "unknown"


def _subscription_status(record: dict, cfg: dict) -> str:
    for value in ((record.get("auth") or {}).get("subscription_status")
                  if isinstance(record.get("auth"), dict) else None,
                  record.get("subscription_status"), cfg.get("subscription_status")):
        status = _normal_subscription(value)
        if status != "unknown":
            return status
    return "unknown"


def _billing_source(record: dict, cfg: dict) -> str:
    for value in ((record.get("auth") or {}).get("billing_source")
                  if isinstance(record.get("auth"), dict) else None,
                  record.get("billing_source"), cfg.get("billing_source")):
        text = str(value or "").strip().lower()
        if text:
            return text
    return "unknown"


def _runtime_facts(record: dict, cfg: dict, runtime: dict | None) -> dict:
    installed = _bool(runtime.get("installed") if isinstance(runtime, dict) and "installed" in runtime
                      else record.get("installed"), False)
    executable = ""
    if isinstance(runtime, dict):
        executable = str(runtime.get("executable") or "")
    if not executable:
        executable = str(record.get("executable") or "")
    exists: bool | None = None
    if isinstance(runtime, dict) and runtime.get("executable_exists") is not None:
        exists = _bool(runtime.get("executable_exists"), False)
    elif executable:
        try:
            exists = Path(executable).is_file()
        except OSError:
            exists = None
    verified = False
    runtime_has_verification = isinstance(runtime, dict) and "verified" in runtime
    if runtime_has_verification:
        raw = runtime.get("verified")
        verified = (_bool(raw.get("execute"), False) if isinstance(raw, dict)
                    else _bool(raw, False))
    if not runtime_has_verification:
        raw = cfg.get("verified")
        if isinstance(raw, dict):
            verified = _bool(raw.get("execute"), False)
        elif raw is not None:
            verified = _bool(raw, False)
        if not verified:
            raw = record.get("verified")
            if isinstance(raw, dict):
                verified = _bool(raw.get("execute"), False)
            elif raw is not None:
                verified = _bool(raw, False)
    headless = record.get("headless")
    return {
        "installed": installed,
        "executable": executable,
        "executable_exists": exists,
        "verified": verified,
        "headless": None if headless is None else _bool(headless, False),
        "models": list(record.get("models") or []),
    }


# ---------------------------------------------------------------------------
# the single decision
# ---------------------------------------------------------------------------

def _decision(*, allowed: bool, code: str, reason: str, project: Path,
              client: str, entrypoint: str, role: str, model: str,
              required: tuple, checks: dict, policy: dict | None = None,
              global_policy: dict | None = None) -> dict:
    family = _family(client)
    return {
        "schema": SCHEMA,
        "allowed": bool(allowed),
        "code": code,
        "reason": reason,
        "project": str(project),
        "project_key": (policy or {}).get("key"),
        "project_source": (policy or {}).get("source"),
        "project_explicit": bool((policy or {}).get("explicit")),
        "client": client,
        "client_family": family,
        "policy_client": _policy_key(client),
        "entrypoint": entrypoint,
        "role": role,
        "model": model,
        "required_capabilities": list(required),
        "checks": checks,
        "global_policy_source": (global_policy or {}).get("source"),
        "quota": None,
        "reservation_id": None,
        "operation_kind": None,
    }


def _fmt_checks(checks: dict, key: str, ok: bool, code: str = "", detail: str = "") -> None:
    checks[key] = {"ok": bool(ok), "code": code if not ok else "OK",
                   "detail": detail}


def evaluate(*, project, client: str, entrypoint: str = "worker",
             role: str = "execute", model: str | None = None,
             required_capabilities: Iterable[str] | None = None,
             reasoning_effort: str | None = None,
             origin: str | None = None,
             root=None, global_policy: dict | None = None,
             project_policy: dict | None = None,
             discovery: dict | None = None,
             runtime: dict | None = None,
             capabilities: Iterable[str] | None = None,
             explicit_local: bool = False,
             allow_deferred_model: bool = False) -> dict:
    """Evaluate authorization without reserving any budget.

    This is the pure policy half used for routing/preflight.  ``authorize``
    calls it and then the existing quota Gateway.
    """
    project_dir = Path(project).resolve() if project else Path.cwd()
    base = _root(root)
    entry = str(entrypoint or "worker").strip().lower()
    role_text = str(role or "execute").strip().lower()
    client_text = str(client or "").strip().lower()
    family = _family(client_text)
    policy = project_policy if isinstance(project_policy, dict) else load_project_policy(project_dir, base)
    glob = global_policy if isinstance(global_policy, dict) else load_global_policy(base)
    required = tuple(required_capabilities or ROLE_CAPABILITIES.get(role_text, ("text",)))
    checks: dict = {}

    if entry not in ENTRYPOINTS:
        _fmt_checks(checks, "entrypoint", False, "UNKNOWN_ENTRYPOINT",
                    "entrypoint %r is not gated" % entry)
        return _decision(allowed=False, code="UNKNOWN_ENTRYPOINT",
                         reason="unknown entrypoint %r" % entry,
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=str(model or ""), required=required,
                         checks=checks, policy=policy, global_policy=glob)
    _fmt_checks(checks, "entrypoint", True)

    origin_key = str(origin or "").strip().lower()
    forbid = set(glob.get("global_forbid_clients") or [])
    origin_forbid = set((glob.get("origin_forbid_clients") or {}).get(origin_key, []))
    if family != "local" and (family in forbid or client_text in forbid
                              or family in origin_forbid or client_text in origin_forbid):
        code = ("GLOBAL_CLIENT_FORBIDDEN"
                if family in forbid or client_text in forbid
                else "CLIENT_FORBIDDEN_FOR_ORIGIN")
        _fmt_checks(checks, "global_forbid", False, code,
                    "client %s is globally forbidden (source: %s)"
                    % (family, glob.get("source")))
        return _decision(allowed=False, code=code,
                         reason="client %s is forbidden%s" % (
                             family, " globally" if code == "GLOBAL_CLIENT_FORBIDDEN"
                             else " for origin " + origin_key),
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=str(model or ""), required=required,
                         checks=checks, policy=policy, global_policy=glob)
    _fmt_checks(checks, "global_forbid", True)

    cfg, declared = _client_config(policy, client_text) if policy.get("known") else ({}, [])
    _fmt_checks(checks, "project", bool(policy.get("known")),
                "" if policy.get("known") else "PROJECT_NOT_AUTHORIZED",
                "source=%s" % (policy.get("source") or "none"))

    caps = tuple(capabilities) if capabilities is not None else (
        tuple(cfg.get("capabilities")) if cfg.get("capabilities") else CLIENT_CAPABILITIES.get(family, ())
    )

    if family == "local":
        # Local is the only path that is allowed without a project block: it
        # sends no model request.  It still has to be enabled if the project
        # explicitly disabled it.
        if cfg and not _bool(cfg.get("enabled"), True):
            _fmt_checks(checks, "client", False, "CLIENT_DISABLED",
                        "local is explicitly disabled for this project")
            return _decision(allowed=False, code="CLIENT_DISABLED",
                             reason="local is explicitly disabled", project=project_dir,
                             client=client_text, entrypoint=entry, role=role_text,
                             model="local/deterministic", required=required,
                             checks=checks, policy=policy, global_policy=glob)
        _fmt_checks(checks, "client", True)
        missing = [item for item in required if item not in caps]
        if missing:
            _fmt_checks(checks, "capability", False, "CAPABILITY_MISSING",
                        "local lacks: %s" % ", ".join(sorted(missing)))
            return _decision(allowed=False, code="CAPABILITY_MISSING",
                             reason="local cannot satisfy %s" % ", ".join(sorted(missing)),
                             project=project_dir, client=client_text, entrypoint=entry,
                             role=role_text, model="local/deterministic", required=required,
                             checks=checks, policy=policy, global_policy=glob)
        _fmt_checks(checks, "capability", True)
        _fmt_checks(checks, "model", True, detail="local/deterministic")
        _fmt_checks(checks, "auth", True, detail="zero-model")
        _fmt_checks(checks, "subscription", True, detail="zero-model")
        _fmt_checks(checks, "runtime", True, detail="built-in")
        return _decision(allowed=True, code="ALLOW", reason="local zero-model path",
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model="local/deterministic", required=required,
                         checks=checks, policy=policy, global_policy=glob)

    if not policy.get("known"):
        return _decision(allowed=False, code=str(policy.get("code") or "PROJECT_NOT_AUTHORIZED"),
                         reason=str(policy.get("reason") or "project is not declared"),
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=str(model or ""), required=required,
                         checks=checks, policy=policy, global_policy=glob)

    # C3: a plan may name a client that this project has explicitly marked as
    # "plan only" (the offline demo's antigravity/doubao steps).  This never
    # authorizes a send: it is honoured only while building a plan
    # (allow_deferred_model=True), and every execution path calls decide()
    # without that flag and is refused with PLAN_ONLY_CLIENT.
    plan_only = {str(item).strip().lower()
                 for item in ((policy.get("block") or {}).get("plan_only_clients") or [])}
    if family in plan_only:
        if not allow_deferred_model:
            _fmt_checks(checks, "plan_only", False, "PLAN_ONLY_CLIENT",
                        "client %s is declared plan-only for this project" % family)
            return _decision(allowed=False, code="PLAN_ONLY_CLIENT",
                             reason="client %s may appear in a plan but is not authorized to send"
                             % family, project=project_dir, client=client_text,
                             entrypoint=entry, role=role_text, model=str(model or ""),
                             required=required, checks=checks, policy=policy,
                             global_policy=glob)
        _fmt_checks(checks, "plan_only", True, detail="planning only; no model call")
        return _decision(allowed=True, code="PLAN_ONLY_PLAN_AUTHORIZED",
                         reason="client %s is declared plan-only; planning records the step, execution will be refused"
                         % family, project=project_dir, client=client_text,
                         entrypoint=entry, role=role_text, model=str(model or ""),
                         required=required, checks=checks, policy=policy,
                         global_policy=glob)

    _fmt_checks(checks, "client", _bool(cfg.get("enabled"), False),
                "" if _bool(cfg.get("enabled"), False) else "CLIENT_DISABLED",
                "declared=%d source=%s" % (len(declared), policy.get("source")))
    if not _bool(cfg.get("enabled"), False):
        return _decision(allowed=False, code="CLIENT_DISABLED",
                         reason="client %s is not enabled for this project" % family,
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=str(model or ""), required=required,
                         checks=checks, policy=policy, global_policy=glob)

    # Planning may record a project-authorized online step before its runtime
    # is authenticated/verified. Execution must call evaluate without this
    # flag and recheck every live condition immediately before quota/send.
    # Project declaration, enablement, capabilities, model and tier remain
    # mandatory here.
    if allow_deferred_model:
        missing = [item for item in required if item not in caps]
        if missing:
            return _decision(allowed=False, code="CAPABILITY_MISSING",
                             reason="client %s lacks %s" % (family, ", ".join(missing)),
                             project=project_dir, client=client_text, entrypoint=entry,
                             role=role_text, model=str(model or ""), required=required,
                             checks=checks, policy=policy, global_policy=glob)
        requested_model = str(model or cfg.get("default_model") or cfg.get("model") or "").strip()
        if glob.get("require_model_for_online", True) and not requested_model:
            return _decision(allowed=False, code="MODEL_REQUIRED",
                             reason="no explicit model for %s" % family,
                             project=project_dir, client=client_text, entrypoint=entry,
                             role=role_text, model="", required=required,
                             checks=checks, policy=policy, global_policy=glob)
        catalog = list(cfg.get("models") or [])
        if catalog and requested_model not in catalog:
            return _decision(allowed=False, code="MODEL_NOT_AUTHORIZED",
                             reason="model %r is not in the project catalog" % requested_model,
                             project=project_dir, client=client_text, entrypoint=entry,
                             role=role_text, model=requested_model, required=required,
                             checks=checks, policy=policy, global_policy=glob)
        tiers = _as_tuple(cfg.get("reasoning_tiers") or cfg.get("reasoning_levels"))
        effort = str(reasoning_effort or cfg.get("reasoning_effort") or cfg.get("effort") or "").strip().lower()
        if tiers and (not effort or effort not in tiers):
            code = "REASONING_TIER_REQUIRED" if not effort else "REASONING_TIER_INVALID"
            return _decision(allowed=False, code=code,
                             reason="reasoning tier is missing or not authorized",
                             project=project_dir, client=client_text, entrypoint=entry,
                             role=role_text, model=requested_model, required=required,
                             checks=checks, policy=policy, global_policy=glob)
        return _decision(allowed=True, code="PLAN_AUTHORIZED_RUNTIME_DEFERRED",
                         reason="project authorization and requested model are valid; live runtime checks are deferred until execution",
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)

    record = _discovery_record(base, client_text, runtime, discovery)
    auth = _auth_status(record, cfg)
    subscription = _subscription_status(record, cfg)
    billing = _billing_source(record, cfg)
    runtime_facts = _runtime_facts(record, cfg, runtime)
    requested_model = str(model or cfg.get("default_model") or cfg.get("model") or "").strip()

    _fmt_checks(checks, "auth", auth == "ready",
                "" if auth == "ready" else "AUTH_NOT_READY", "status=%s" % auth)
    if glob.get("require_auth_for_online", True) and auth != "ready":
        return _decision(allowed=False, code="AUTH_NOT_READY",
                         reason="client %s is not authenticated (status=%s)" % (family, auth),
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)

    _fmt_checks(checks, "subscription", subscription == "available",
                "" if subscription == "available" else
                ("SUBSCRIPTION_UNKNOWN" if subscription == "unknown" else "SUBSCRIPTION_INVALID"),
                "status=%s" % subscription)
    if glob.get("require_subscription_for_online", True) and subscription != "available":
        code = "SUBSCRIPTION_UNKNOWN" if subscription == "unknown" else "SUBSCRIPTION_INVALID"
        return _decision(allowed=False, code=code,
                         reason="client %s subscription is %s" % (family, subscription),
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)

    _fmt_checks(checks, "billing", True, detail="source=%s" % billing)
    if glob.get("require_billing_source") and billing == "unknown":
        _fmt_checks(checks, "billing", False, "BILLING_SOURCE_REQUIRED")
        return _decision(allowed=False, code="BILLING_SOURCE_REQUIRED",
                         reason="billing source is unknown for %s" % family,
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)

    runtime_ok = runtime_facts["installed"] and runtime_facts["executable_exists"] is not False
    runtime_code = "OK"
    runtime_detail = "installed=%s executable=%s verified=%s" % (
        runtime_facts["installed"], runtime_facts["executable_exists"],
        runtime_facts["verified"])
    if not runtime_facts["installed"]:
        runtime_ok, runtime_code = False, "RUNTIME_NOT_INSTALLED"
    elif runtime_facts["executable_exists"] is False:
        runtime_ok, runtime_code = False, "EXECUTABLE_MISSING"
    elif runtime_facts["headless"] is False:
        runtime_ok, runtime_code = False, "HEADLESS_UNAVAILABLE"
    elif glob.get("require_runtime_verified", True) and not runtime_facts["verified"]:
        runtime_ok, runtime_code = False, "RUNTIME_UNVERIFIED"
    _fmt_checks(checks, "runtime", runtime_ok, "" if runtime_ok else runtime_code, runtime_detail)
    if not runtime_ok:
        return _decision(allowed=False, code=runtime_code,
                         reason="client %s is not runnable (%s)" % (family, runtime_detail),
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)

    missing = [item for item in required if item not in caps]
    _fmt_checks(checks, "capability", not missing,
                "" if not missing else "CAPABILITY_MISSING",
                "has=%s missing=%s" % (",".join(caps), ",".join(missing)))
    if missing:
        return _decision(allowed=False, code="CAPABILITY_MISSING",
                         reason="client %s lacks %s" % (family, ", ".join(missing)),
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)

    if glob.get("require_model_for_online", True) and not requested_model:
        _fmt_checks(checks, "model", False, "MODEL_REQUIRED",
                    "no explicit model and no project default_model")
        return _decision(allowed=False, code="MODEL_REQUIRED",
                         reason="no explicit model for %s" % family,
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model="", required=required,
                         checks=checks, policy=policy, global_policy=glob)
    catalog = list(cfg.get("models") or runtime_facts.get("models") or [])
    if catalog and requested_model not in catalog:
        _fmt_checks(checks, "model", False, "MODEL_NOT_AUTHORIZED",
                    "model=%s catalog=%s" % (requested_model, catalog))
        return _decision(allowed=False, code="MODEL_NOT_AUTHORIZED",
                         reason="model %r is not in the project catalog" % requested_model,
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)
    _fmt_checks(checks, "model", True,
                detail="model=%s catalog=%s" % (requested_model,
                                                "explicit" if catalog else "unspecified"))

    tiers = _as_tuple(cfg.get("reasoning_tiers") or cfg.get("reasoning_levels"))
    effort = str(reasoning_effort or cfg.get("reasoning_effort") or cfg.get("effort") or "").strip().lower()
    if tiers and not effort:
        _fmt_checks(checks, "reasoning", False, "REASONING_TIER_REQUIRED",
                    "allowed=%s" % (",".join(tiers)))
        return _decision(allowed=False, code="REASONING_TIER_REQUIRED",
                         reason="reasoning tier is required but missing",
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)
    if tiers and effort not in tiers:
        _fmt_checks(checks, "reasoning", False, "REASONING_TIER_INVALID",
                    "requested=%s allowed=%s" % (effort, ",".join(tiers)))
        return _decision(allowed=False, code="REASONING_TIER_INVALID",
                         reason="reasoning tier %r is not allowed" % effort,
                         project=project_dir, client=client_text, entrypoint=entry,
                         role=role_text, model=requested_model, required=required,
                         checks=checks, policy=policy, global_policy=glob)
    _fmt_checks(checks, "reasoning", True, detail=effort or "not-required")

    return _decision(allowed=True, code="ALLOW",
                     reason="project, client, capability, model and runtime checks passed",
                     project=project_dir, client=client_text, entrypoint=entry,
                     role=role_text, model=requested_model, required=required,
                     checks=checks, policy=policy, global_policy=glob)


def authorize(*, project, client: str, entrypoint: str = "worker",
              role: str = "execute", model: str | None = None,
              required_capabilities: Iterable[str] | None = None,
              reasoning_effort: str | None = None,
              origin: str | None = None,
              acquire: bool = True, task_id: str | None = None,
              step_id: str | None = None, root=None,
              global_policy: dict | None = None,
              project_policy: dict | None = None,
              discovery: dict | None = None,
              runtime: dict | None = None,
              capabilities: Iterable[str] | None = None,
              explicit_local: bool = False) -> dict:
    """The only authorization entry point used by send paths.

    When ``acquire=True`` the existing quota Gateway is called exactly once
    after every policy check passed.  A deny never reserves or sends.
    """
    effective_origin = str(origin or entrypoint or "").strip().lower()
    result = evaluate(project=project, client=client, entrypoint=entrypoint,
                      role=role, model=model,
                      required_capabilities=required_capabilities,
                      reasoning_effort=reasoning_effort, origin=effective_origin, root=root,
                      global_policy=global_policy, project_policy=project_policy,
                      discovery=discovery, runtime=runtime,
                      capabilities=capabilities, explicit_local=explicit_local)
    if not result.get("allowed") or not acquire:
        return result

    project_dir = Path(project).resolve()
    family = result["client_family"]
    quota_client = result["client"]
    try:
        from personal import quota
    except ImportError:
        result["allowed"] = False
        result["code"] = "AUTHORITY_UNAVAILABLE"
        result["reason"] = "the quota Gateway is unavailable"
        _fmt_checks(result["checks"], "quota", False, "AUTHORITY_UNAVAILABLE")
        return result

    circuit = quota.circuit_allow(project_dir, quota_client)
    if not circuit.get("allowed"):
        result["allowed"] = False
        result["code"] = "CLIENT_CIRCUIT_OPEN"
        result["reason"] = "client %s circuit %s (%s), retry_after=%s" % (
            quota_client, circuit.get("state"), circuit.get("reason"),
            circuit.get("retry_after"))
        _fmt_checks(result["checks"], "quota", False, "CLIENT_CIRCUIT_OPEN",
                    result["reason"])
        return result

    decision = quota.acquire(
        entrypoint=result["entrypoint"], project=project_dir,
        client=quota_client, model=result.get("model") or None,
        role=result["role"], task_id=task_id, step_id=step_id,
        origin=effective_origin, runtime=runtime, discovery=discovery,
        reasoning_effort=reasoning_effort)
    result["quota"] = decision
    if not decision.get("allowed"):
        result["allowed"] = False
        result["code"] = str(decision.get("code") or "QUOTA_DENIED")
        result["reason"] = "quota denied: %s" % (decision.get("reason")
                                                 or decision.get("code"))
        _fmt_checks(result["checks"], "quota", False, result["code"], result["reason"])
        return result
    result["reservation_id"] = decision.get("reservation_id")
    result["operation_kind"] = decision.get("operation_kind")
    _fmt_checks(result["checks"], "quota", True,
                detail="reservation=%s" % decision.get("reservation_id"))
    return result


# ---------------------------------------------------------------------------
# routing helpers
# ---------------------------------------------------------------------------

def _candidate_order(policy: dict, candidates: Iterable[str] | None) -> list[str]:
    if candidates is not None:
        return [str(item).strip().lower() for item in candidates if str(item).strip()]
    block = policy.get("block") if isinstance(policy.get("block"), dict) else {}
    order = list(block.get("preferred_clients") or [])
    for layer in policy.get("layers") or []:
        defaults = layer.get("defaults") if isinstance(layer.get("defaults"), dict) else {}
        order.extend(defaults.get("fallback_order") or [])
    order.extend(["deepseek", "codex", "doubao", "workbuddy", "opencode",
                  "antigravity", "local"])
    unique: list[str] = []
    for item in order:
        item = str(item).strip().lower()
        if item and item not in unique:
            unique.append(item)
    return unique


def allowed_agents(*, project, entrypoint: str = "workflow", role: str = "implement",
                   candidates: Iterable[str] | None = None,
                   required_capabilities: Iterable[str] | None = None,
                   model_by_client: dict | None = None,
                   reasoning_effort: str | None = None,
                   root=None, global_policy: dict | None = None,
                   project_policy: dict | None = None,
                   discovery: dict | None = None,
                   runtime_by_client: dict | None = None) -> dict:
    """Return the subset of candidates that would pass policy checks.

    No quota is reserved; this is for routing only.  A client that passes here
    can still be denied by the budget step later, which is exactly the desired
    ordering: never select a client that cannot legally run.
    """
    policy = project_policy if isinstance(project_policy, dict) else load_project_policy(project, root)
    models = model_by_client or {}
    runtimes = runtime_by_client or {}
    evaluated: list[dict] = []
    allowed: list[str] = []
    for client in _candidate_order(policy, candidates):
        result = evaluate(
            project=project, client=client, entrypoint=entrypoint, role=role,
            model=models.get(client), required_capabilities=required_capabilities,
            reasoning_effort=reasoning_effort, root=root, global_policy=global_policy,
            project_policy=policy, discovery=discovery, runtime=runtimes.get(client))
        evaluated.append({"client": client, "allowed": result["allowed"],
                          "code": result["code"], "reason": result["reason"]})
        if result["allowed"]:
            allowed.append(client)
    return {"allowed": allowed, "evaluated": evaluated,
            "blocked": not bool(allowed)}


def resolve_client(*, project, role: str = "implement",
                   entrypoint: str = "controller",
                   candidates: Iterable[str] | None = None,
                   required_capabilities: Iterable[str] | None = None,
                   model_by_client: dict | None = None,
                   reasoning_effort: str | None = None,
                   root=None, global_policy: dict | None = None,
                   project_policy: dict | None = None,
                   discovery: dict | None = None,
                   runtime_by_client: dict | None = None) -> dict:
    """Pick the first explicitly authorized, capability-matching client.

    When no online client is authorized, Local is only selected if it satisfies
    the required capabilities.  Code generation therefore ends in a clear
    ``BLOCKED`` result instead of being silently downgraded to Local.
    """
    required = tuple(required_capabilities or ROLE_CAPABILITIES.get(
        str(role or "execute").strip().lower(), ("text",)))
    scan = allowed_agents(project=project, entrypoint=entrypoint, role=role,
                          candidates=candidates, required_capabilities=required,
                          model_by_client=model_by_client,
                          reasoning_effort=reasoning_effort, root=root,
                          global_policy=global_policy, project_policy=project_policy,
                          discovery=discovery, runtime_by_client=runtime_by_client)
    if scan["allowed"]:
        return {"agent": scan["allowed"][0], "allowed": True, "code": "ALLOW",
                "required_capabilities": list(required),
                "evaluated": scan["evaluated"], "blocked": False}
    return {"agent": None, "allowed": False, "code": "NO_AUTHORIZED_CLIENT",
            "reason": "no authorized client satisfies %s" % ", ".join(required),
            "required_capabilities": list(required),
            "evaluated": scan["evaluated"], "blocked": True}


def global_forbidden(root=None, override: dict | None = None) -> list[str]:
    return list(load_global_policy(root, override).get("global_forbid_clients") or [])


# Compatibility API for older callers. ``evaluate`` and ``authorize`` above
# remain the only policy implementation; these wrappers only shape responses.
MODEL_CALL = "model_call"
ZERO_MODEL = "local_zero_model"


def load_policy() -> dict:
    policy = load_global_policy()
    # Legacy hard locks remain scoped to their callers; they cannot disable
    # an owner's explicit Codex policy for ordinary project work.
    scoped = dict(policy.get("origin_forbid_clients") or {})
    for origin in ("token_saver", "client_gate", "registry", "client_adapters"):
        scoped[origin] = sorted(set(scoped.get(origin) or ()) | {"codex"})
    policy["origin_forbid_clients"] = scoped
    return policy


def forbidden_clients(origin: str | None = None) -> frozenset[str]:
    policy = load_global_policy()
    clients = set(policy.get("global_forbid_clients") or [])
    clients.update((policy.get("origin_forbid_clients") or {}).get(
        str(origin or "").strip().lower(), []))
    return frozenset(clients)


def capability_decision(*, client: str, role: str = "execute",
                        required_capabilities: Iterable[str] | None = None,
                        origin: str | None = None, entrypoint: str = "worker",
                        model: str | None = None) -> dict:
    """Planning-only check; online project authorization is checked at send time."""
    family = _family(client)
    entry = "controller" if entrypoint == "hybrid" else entrypoint
    glob = load_global_policy()
    if family not in CLIENT_CAPABILITIES:
        return _decision(allowed=False, code="UNKNOWN_CLIENT",
                         reason="client %r is not known" % client,
                         project=_ROOT, client=str(client), entrypoint=entry,
                         role=role, model=str(model or ""), required=(), checks={})
    if family in forbidden_clients(origin) or str(client).strip().lower() in forbidden_clients(origin):
        code = ("GLOBAL_CLIENT_FORBIDDEN" if family in (glob.get("global_forbid_clients") or [])
                else "CLIENT_FORBIDDEN_FOR_ORIGIN")
        return _decision(allowed=False, code=code,
                         reason="client %s is forbidden for this entry point" % family,
                         project=_ROOT, client=str(client), entrypoint=entry,
                         role=role, model=str(model or ""), required=(), checks={})
    required = tuple(required_capabilities or ROLE_CAPABILITIES.get(
        str(role or "execute").strip().lower(), ("text",)))
    missing = sorted(set(required) - set(CLIENT_CAPABILITIES.get(family, ())))
    if glob.get("offline") and family != "local":
        missing = missing or ["offline policy"]
    if missing:
        return _decision(allowed=False, code="CAPABILITY_MISSING",
                         reason="client %s lacks: %s" % (family, ", ".join(missing)),
                         project=_ROOT, client=str(client), entrypoint=entry,
                         role=role, model=str(model or ""), required=required, checks={})
    return {"allowed": True, "code": "PREFLIGHT_CAPABLE",
            "reason": "capability matches; project authorization is deferred to send time",
            "client": str(client).strip().lower(), "client_family": family,
            "entrypoint": entry, "role": role, "model": model,
            "required_capabilities": list(required), "preflight_only": True}


def decide(*, client: str, entrypoint: str = "hybrid", model: str | None = None,
           role: str = "execute", origin: str | None = None, project=None,
           allow_deferred_model: bool = False,
           strict_model: bool = False,
           runtime: dict | None = None,
           discovery: dict | None = None,
           reasoning_effort: str | None = None) -> dict:
    entry = "controller" if entrypoint == "hybrid" else entrypoint
    if project is None:
        # Token-Saver may hand work to an online Worker only for a concrete,
        # project-scoped authorization check.  Do not treat its offline
        # preflight as a blanket Codex capability grant, and do not rewrite
        # the origin to make the request pass.
        if _family(client) != "local" and str(origin or "").strip().lower() == "token_saver":
            result = _decision(
                allowed=False, code="PROJECT_REQUIRED_FOR_ONLINE",
                reason="Token-Saver online handoff requires an explicit project authorization",
                project=Path.cwd(), client=str(client).strip().lower(),
                entrypoint=entry, role=role, model=str(model or ""),
                required=ROLE_CAPABILITIES.get(str(role or "execute").lower(), ("text",)),
                checks={"project": {"passed": False, "code": "PROJECT_REQUIRED_FOR_ONLINE"}},
            )
            result.setdefault("reason_code", result.get("code"))
            result.setdefault("reason_detail", result.get("reason"))
            return result
        result = capability_decision(client=client, role=role, origin=origin,
                                     entrypoint=entrypoint, model=model)
        if strict_model and model and client in ONLINE_CLIENTS:
            catalog = _client_config(load_project_policy(_ROOT), str(client))[0]
            if model not in (catalog.get("models") or []):
                result.update(allowed=False, code="MODEL_NOT_IN_CATALOG",
                              reason="model %r is not authorized" % model)
    else:
        result = evaluate(project=project, client=client, entrypoint=entry,
                          role=role, model=model, origin=origin,
                          reasoning_effort=reasoning_effort,
                          allow_deferred_model=allow_deferred_model,
                          runtime=runtime, discovery=discovery)
    result.setdefault("reason_code", result.get("code"))
    result.setdefault("reason_detail", result.get("reason"))
    return result


def is_allowed(client: str, *, origin: str | None = None,
                entrypoint: str = "hybrid", model: str | None = None,
                allow_deferred_model: bool = True) -> bool:
    return bool(decide(client=client, origin=origin, entrypoint=entrypoint,
                       model=model, allow_deferred_model=allow_deferred_model)["allowed"])


__all__ = [
    "SCHEMA", "ENTRYPOINTS", "ONLINE_CLIENTS", "LOCAL_CLIENTS",
    "CLIENT_CAPABILITIES", "ROLE_CAPABILITIES",
    "load_global_policy", "load_project_policy", "evaluate", "authorize",
    "allowed_agents", "resolve_client", "global_forbidden", "load_policy",
    "forbidden_clients", "capability_decision", "decide", "is_allowed",
    "MODEL_CALL", "ZERO_MODEL",
]
