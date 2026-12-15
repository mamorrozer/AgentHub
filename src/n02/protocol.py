# -*- coding: utf-8 -*-
"""N02 task draft protocol: fixed structure, canonical digest, path boundary.

This module is deliberately pure (no I/O beyond reading declared files).  It
answers one question only: "is this draft a well-formed, in-scope task request
for a registered project, and what exactly does its content digest cover?"

Nothing here approves, queues or executes.  A draft is untrusted input written
by a remote client (ChatGPT over Remote Desktop Commander); every field is
re-validated locally.

Semantics are reused from LB02-A (``submit_task_draft``): one submission is one
draft, a content hash binds the draft, and an idempotency key identifies the
same submission.  The LB02-A *worker queue* (worker tokens, leases, requeue on
lease expiry) is intentionally NOT reused.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

SCHEMA = "agenthub.n02.task-draft/1"
SCHEMA_V2 = "agenthub.n02.task-draft/2"
SCHEMA_V3 = "agenthub.n02.task-draft/3"
SCHEMA_V4 = "agenthub.n02.task-draft/4"
RESULT_SCHEMA = "agenthub.n02.result/1"
RESULT_SCHEMA_V2 = "agenthub.n02.result/2"
APPROVAL_SCHEMA = "agenthub.n02.approval/1"
HANDOFF_SCHEMA = "agenthub.controller.worker-handoff/1"  # L04-compatible shape
CONTROLLER_CONTRACT = "agenthub.controller.l0-plan/1"

# Exactly the eleven fixed fields of the N02 draft, in order.
FIELDS = (
    "task_id",
    "project_id",
    "goal",
    "constraints",
    "allowed_files",
    "expected_artifacts",
    "required_capabilities",
    "preferred_worker",
    "budget",
    "expires_at",
    "idempotency_key",
)
# "schema" is accepted as a sibling marker, nothing else.
ACCEPTED_KEYS = FIELDS + ("schema",)
# The v2 draft adds one optional object: the locally approved workflow
# template selection.  No other extension is accepted.
WORKFLOW_FIELDS = ("template", "owned_files", "requirement_id", "interface",
                   "risk", "kind")
ACCEPTED_KEYS_V2 = FIELDS + ("schema", "workflow")
# The v3 draft adds one optional object: a *declaration* of the online worker
# that a separate, approved runner would use.  N02 itself never launches it.
ACCEPTED_KEYS_V3 = FIELDS + ("schema", "handoff")
HANDOFF_CLIENTS = {"deepseek"}
HANDOFF_FIELDS = ("client", "model", "max_model_requests")
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,40}$")
MAX_HANDOFF_REQUESTS = 1

TASK_ID_RE = re.compile(r"^N02-[A-Z0-9][A-Z0-9-]{3,40}$")
IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
PLAIN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")

# Capabilities the built-in Local adapter actually has (personal.authorization
# CLIENT_CAPABILITIES["local"]).  A draft cannot declare more than this.
LOCAL_CAPABILITIES = ("text", "file_write", "run", "review", "deterministic")
LOCAL_WORKER = "local"

# File names that must never be pulled into a task workspace: credentials and
# local configuration.  The task never reads, copies or records secrets.
DENIED_NAMES = {
    ".env", ".env.local", ".env.production", "credentials", "credentials.json",
    "secrets.json", "id_rsa", "id_ed25519", ".netrc", ".pgpass", ".npmrc",
    ".pypirc", "token", "tokens.json", "auth.json",
}
DENIED_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".keystore", ".jks", ".kdbx")
DENIED_SEGMENTS = {".git", ".ssh", ".gnupg", "node_modules"}

MAX_FILES = 10
MAX_FILE_BYTES = 65536
MAX_TOTAL_BYTES = 262144
MAX_CONSTRAINTS = 10
MAX_EXPECTED = 10
MAX_HORIZON = timedelta(days=7)
MIN_RUNTIME_SECONDS = 1
MAX_RUNTIME_SECONDS = 600


class DraftError(ValueError):
    """A draft is malformed or out of scope. ``code`` is machine-readable."""

    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


# --------------------------------------------------------------------- digests

def canonical_json(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def same_path(left: str, right: str) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def within(root: str, target: str) -> bool:
    return Path(target).resolve().is_relative_to(Path(root).resolve())


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise DraftError("EXPIRES_AT_NO_TIMEZONE", "expires_at must carry a timezone")
    return parsed.astimezone(timezone.utc)


# ------------------------------------------------------------------- identity

def project_marker(project_root: Path) -> dict:
    """Read and verify the project identity marker of a registered project."""
    marker_path = project_root / "project.json"
    if not marker_path.is_file():
        raise DraftError("PROJECT_NOT_REGISTERED",
                         "project.json is missing for %s" % project_root.name)
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise DraftError("PROJECT_MARKER_INVALID", "project.json is not valid JSON: %s" % exc)
    if not isinstance(marker, dict) or marker.get("schema") != "agenthub.n02.project/1":
        raise DraftError("PROJECT_MARKER_INVALID", "project.json schema must be agenthub.n02.project/1")
    project_id = str(marker.get("project_id") or "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,40}", project_id):
        raise DraftError("PROJECT_MARKER_INVALID", "project_id must be lowercase words with dashes")
    content_root = str(marker.get("content_root") or "files")
    if content_root != "files":
        raise DraftError("PROJECT_MARKER_INVALID", "content_root must be the fixed 'files' directory")
    return {"project_id": project_id, "content_root": content_root,
            "identity": sha256_text(canonical_json({
                "schema": marker["schema"], "project_id": project_id,
                "content_root": content_root})),
            "workflow": marker.get("workflow") if isinstance(marker.get("workflow"), dict)
            else {},
            "name": str(marker.get("name") or project_id)}


# --------------------------------------------------------------- file scoping

def _sensitive(rel: str) -> bool:
    lowered = rel.lower()
    parts = [p for p in PurePosixPath(lowered).parts if p]
    if any(segment in DENIED_SEGMENTS for segment in parts):
        return True
    name = parts[-1] if parts else ""
    if name in DENIED_NAMES:
        return True
    if name.endswith(DENIED_SUFFIXES):
        return True
    return False


def scope_file(content_root: Path, rel: str) -> dict:
    """Resolve one declared relative path inside the project content root.

    Rejects absolute paths, traversal, non-regular files, symlink/reparse
    escapes, credential-looking names and oversized files.  Returns the
    normalised relative path plus the sha256 of the bytes that the approval
    will bind.
    """
    if not isinstance(rel, str) or not rel.strip():
        raise DraftError("PATH_EMPTY", "allowed_files entries must be non-empty strings")
    if len(rel) > 200:
        raise DraftError("PATH_TOO_LONG", "allowed_files entry exceeds 200 characters")
    if rel != rel.strip():
        raise DraftError("PATH_UNSAFE", "path has leading or trailing whitespace")
    text = rel.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise DraftError("PATH_ABSOLUTE", "allowed_files must be relative: %r" % rel)
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise DraftError("PATH_TRAVERSAL", "allowed_files must not traverse parents: %r" % rel)
    reserved = {"CON", "PRN", "AUX", "NUL", *{"COM%d" % i for i in range(1, 10)},
                *{"LPT%d" % i for i in range(1, 10)}}
    if any(":" in part or part.endswith((".", " "))
           or part.split(".", 1)[0].upper() in reserved
           or any(ord(ch) < 32 for ch in part) for part in parts):
        raise DraftError("PATH_UNSAFE", "ambiguous Windows file name")
    normalised = "/".join(parts)
    if _sensitive(normalised):
        raise DraftError("PATH_SENSITIVE",
                         "allowed_files refuses credential-like path: %r" % normalised)

    root_real = os.path.realpath(str(content_root))
    candidate = os.path.realpath(os.path.join(root_real, *parts))
    if not within(root_real, candidate):
        raise DraftError("PATH_ESCAPE", "allowed_files escapes the project content root: %r" % rel)
    if not os.path.isfile(candidate):
        raise DraftError("PATH_NOT_A_FILE", "allowed_files is not a regular file: %r" % normalised)
    size = os.path.getsize(candidate)
    if size < 1 or size > MAX_FILE_BYTES:
        raise DraftError("FILE_SIZE", "allowed_files entry must be 1-%d bytes: %r"
                         % (MAX_FILE_BYTES, normalised))
    return {"path": normalised, "sha256": sha256_file(Path(candidate)), "size": size}


def resolve_file(content_root: Path, rel: str) -> Path:
    """Resolve a previously validated relative path (no re-validation of names)."""
    return Path(os.path.join(os.path.realpath(str(content_root)), *rel.split("/")))


# ------------------------------------------------------------------- draft

def _require_str(value, name: str, low: int, high: int) -> str:
    if not isinstance(value, str):
        raise DraftError("FIELD_TYPE", "%s must be a string" % name)
    text = value.strip()
    if len(text) < low or len(text) > high:
        raise DraftError("FIELD_LENGTH", "%s must be %d-%d characters" % (name, low, high))
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in text):
        raise DraftError("FIELD_CONTROL_CHARS", "%s must not contain control characters" % name)
    return text


def _string_list(value, name: str, limit: int, low: int, high: int) -> list[str]:
    if not isinstance(value, list):
        raise DraftError("FIELD_TYPE", "%s must be an array" % name)
    if len(value) > limit:
        raise DraftError("FIELD_LIMIT", "%s must have at most %d entries" % (name, limit))
    out = []
    for item in value:
        if not isinstance(item, str):
            raise DraftError("FIELD_TYPE", "%s entries must be strings" % name)
        text = item.strip()
        if len(text) < low or len(text) > high:
            raise DraftError("FIELD_LENGTH", "%s entries must be %d-%d characters" % (name, low, high))
        out.append(text)
    return out


def _bridge():
    """Import the shared bridge contract/policy only when workflow mode is used."""
    try:
        from n041_bridge import contract  # noqa: WPS433
        from n04_workflows import policy  # noqa: WPS433
    except Exception:
        # Direct protocol use (unit tests, tooling) may not have loaded Config
        # yet; the lab layout puts the bridge in a sibling directory.
        import sys
        root = Path(__file__).resolve().parents[3] / "N04_workflows"
        if root.is_dir():
            for path in (str(root), str(root.parent)):
                if path not in sys.path:
                    sys.path.insert(0, path)
        try:
            from n041_bridge import contract  # noqa: WPS433
            from n04_workflows import policy  # noqa: WPS433
        except Exception as exc:  # noqa: BLE001
            raise DraftError("WORKFLOW_BRIDGE_UNAVAILABLE",
                             "workflow bridge is not importable: %s" % exc)
    return contract, policy


def _digest_files(rows: list[dict]) -> str:
    """N04-compatible digest, without importing N04 for the L0 path."""
    def order(row):
        path = str(row["path"]).replace("\\", "/")
        parts = PurePosixPath(path).parts
        if parts and parts[0] in ("src", "tests", "docs"):
            return (("src", "tests", "docs").index(parts[0]), path)
        if path in ("VERSION", "README.md"):
            return (3 + ("VERSION", "README.md").index(path), path)
        return (99, path)

    payload = [{"path": row["path"], "sha256": row["sha256"]}
               for row in sorted(rows, key=order)]
    return sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _engineering_id(project_id: str, identity: str) -> str:
    return "eng-%s-%s" % (project_id, identity[:12])


def _task_key(input_digest: str, template: str, goal: str,
              owned_files: list, policy_digest: str) -> str:
    payload = {"source": input_digest, "template": template, "goal": goal,
               "owned": sorted(str(p) for p in owned_files),
               "policy": str(policy_digest)}
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "tk-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _l0_policy_digest() -> str:
    return sha256_text(canonical_json({
        "schema": "agenthub.taskbridge.template-policy/1",
        "template": "L0_deterministic",
        "contract": {"level": "L0", "review_required": False,
                     "owned_prefixes": [], "required_capabilities": [],
                     "outbox_artifacts": []},
    }))


def _owned_path(value) -> str:
    if not isinstance(value, str):
        raise DraftError("WORKFLOW_OWNED_TYPE", "owned_files entries must be strings")
    text = value.strip().replace("\\", "/")
    if not text or len(text) > 160:
        raise DraftError("WORKFLOW_OWNED_LENGTH", "owned_files entry length is invalid")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise DraftError("WORKFLOW_OWNED_ABSOLUTE", "owned_files must be relative")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise DraftError("WORKFLOW_OWNED_TRAVERSAL", "owned_files must stay in the workspace")
    if _sensitive(text):
        raise DraftError("WORKFLOW_OWNED_SENSITIVE", "owned_files refuses a sensitive path")
    if not re.fullmatch(r"[A-Za-z0-9._*/-]+", text):
        raise DraftError("WORKFLOW_OWNED_CHARSET", "owned_files has unsupported characters")
    return "/".join(parts)


def _normalize_workflow(raw, *, project: dict) -> tuple[dict, str, str]:
    contract, policy = _bridge()
    if not isinstance(raw, dict):
        raise DraftError("WORKFLOW_TYPE", "workflow must be an object")
    unknown = sorted(set(raw.keys()) - set(WORKFLOW_FIELDS))
    if unknown:
        raise DraftError("WORKFLOW_UNKNOWN_FIELD",
                         "workflow has fields outside the fixed structure: %s" % unknown)
    missing = [name for name in ("template", "owned_files") if name not in raw]
    if missing:
        raise DraftError("WORKFLOW_MISSING_FIELD",
                         "workflow is missing required fields: %s" % missing)
    template = _require_str(raw["template"], "workflow.template", 2, 40)
    if template not in policy.SELECTABLE:
        raise DraftError("WORKFLOW_TEMPLATE_NOT_SELECTABLE",
                         "template %r is not selectable from a remote draft" % template)

    try:
        from n041_bridge import guard  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        raise DraftError("WORKFLOW_BRIDGE_UNAVAILABLE", str(exc))
    allowed = guard.project_allows(project, template)
    if not allowed.get("ok"):
        raise DraftError(allowed["code"], allowed["detail"])

    owned_raw = raw["owned_files"]
    if not isinstance(owned_raw, list):
        raise DraftError("WORKFLOW_OWNED_TYPE", "owned_files must be an array")
    if len(owned_raw) > 20:
        raise DraftError("WORKFLOW_OWNED_LIMIT", "owned_files must have at most 20 entries")
    owned = [_owned_path(item) for item in owned_raw]
    if len(set(owned)) != len(owned):
        raise DraftError("WORKFLOW_OWNED_DUPLICATE", "owned_files contains duplicates")
    for path in owned:
        if not policy.owned_path_allowed(template, path):
            raise DraftError("WORKFLOW_OWNERSHIP_OUTSIDE_TEMPLATE",
                             "%s is outside the %s write area" % (path, template))

    requirement_id = str(raw.get("requirement_id") or "").strip()
    if len(requirement_id) > 64:
        raise DraftError("WORKFLOW_REQUIREMENT_ID", "requirement_id exceeds 64 characters")
    interface = str(raw.get("interface") or "").strip()
    if len(interface) > 500:
        raise DraftError("WORKFLOW_INTERFACE", "interface exceeds 500 characters")
    risk = str(raw.get("risk") or ("high" if template == "D_release" else "low")).lower()
    if risk not in ("low", "medium", "high"):
        raise DraftError("WORKFLOW_RISK", "risk must be low, medium or high")
    default_kind = {"A_quick_fix": "fix", "B_parallel_dev": "build",
                    "C_software_testing": "test", "D_release": "release"}[template]
    kind = str(raw.get("kind") or default_kind).lower()
    if kind not in ("fix", "build", "test", "release"):
        raise DraftError("WORKFLOW_KIND", "kind must be fix/build/test/release")

    contract_value = policy.contract(template)
    return {
        "template": template,
        "owned_files": owned,
        "requirement_id": requirement_id,
        "interface": interface,
        "risk": risk,
        "kind": kind,
        "verification_level": contract_value["level"],
        "review_required": contract_value["review_required"],
    }, policy.template_digest(template), template


def _normalize_handoff(value) -> dict:
    """Validate the v3 online-worker *declaration*.

    A declaration is not a launch: it names the client and one model for a
    separate runner that must be approved on its own.  N02 keeps zero model
    launches and refuses to execute any task that carries a declaration.
    """
    if not isinstance(value, dict):
        raise DraftError("HANDOFF_OBJECT", "handoff must be one JSON object")
    if sorted(value.keys()) != sorted(HANDOFF_FIELDS):
        raise DraftError("HANDOFF_FIELDS",
                         "handoff must contain exactly %s" % (HANDOFF_FIELDS,))
    client = _require_str(value["client"], "handoff.client", 2, 24).lower()
    if client not in HANDOFF_CLIENTS:
        raise DraftError("HANDOFF_CLIENT",
                         "handoff.client must be one of %s" % sorted(HANDOFF_CLIENTS))
    model = _require_str(value["model"], "handoff.model", 3, 40)
    if not MODEL_RE.match(model):
        raise DraftError("HANDOFF_MODEL", "handoff.model is not a plain model id")
    requests = value["max_model_requests"]
    if not isinstance(requests, int) or isinstance(requests, bool) or requests != MAX_HANDOFF_REQUESTS:
        raise DraftError("HANDOFF_REQUESTS",
                         "handoff.max_model_requests must be %d" % MAX_HANDOFF_REQUESTS)
    return {"client": client, "model": model, "max_model_requests": requests}


def normalize_draft(raw, *, project_root: Path, project: dict, moment: datetime | None = None) -> dict:
    """Validate one draft and return the normalised, hashable payload.

    Raises :class:`DraftError` on the first violation; the caller records it and
    never executes anything.
    """
    moment = moment or now_utc()
    if not isinstance(raw, dict):
        raise DraftError("DRAFT_NOT_OBJECT", "draft must be one JSON object")

    draft_schema = str(raw.get("schema") or SCHEMA)
    if draft_schema == SCHEMA_V4:
        # V4 is a bounded multi-unit async job, not an L0 draft.  It has its
        # own fixed field set and derives allowed_files/expected_artifacts from
        # the units so a caller cannot smuggle a second declaration.
        from . import async_protocol
        return async_protocol.normalize(raw, project_root=project_root,
                                        project=project, moment=moment)
    if draft_schema not in (SCHEMA, SCHEMA_V2, SCHEMA_V3):
        raise DraftError("DRAFT_SCHEMA",
                         "schema must be %r, %r, %r or %r"
                         % (SCHEMA, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4))
    if draft_schema == SCHEMA_V3:
        accepted = ACCEPTED_KEYS_V3
    elif draft_schema == SCHEMA_V2:
        accepted = ACCEPTED_KEYS_V2
    else:
        accepted = ACCEPTED_KEYS
    unknown = sorted(set(raw.keys()) - set(accepted))
    if unknown:
        raise DraftError("DRAFT_UNKNOWN_FIELD",
                         "draft has fields outside the fixed structure: %s" % unknown)
    missing = [name for name in FIELDS if name not in raw]
    if missing:
        raise DraftError("DRAFT_MISSING_FIELD", "draft is missing required fields: %s" % missing)

    task_id = _require_str(raw["task_id"], "task_id", 8, 48)
    if not TASK_ID_RE.match(task_id):
        raise DraftError("TASK_ID_INVALID", "task_id must look like N02-XXXXXXXX (uppercase)")
    project_id = _require_str(raw["project_id"], "project_id", 3, 40)
    if project_id != project["project_id"]:
        raise DraftError("PROJECT_ID_MISMATCH",
                         "draft project_id %r is not this project (%r)"
                         % (project_id, project["project_id"]))
    goal = _require_str(raw["goal"], "goal", 1, 2000)
    constraints = _string_list(raw["constraints"], "constraints", MAX_CONSTRAINTS, 1, 300)

    files = raw["allowed_files"]
    if not isinstance(files, list) or not files:
        raise DraftError("ALLOWED_FILES", "allowed_files must be a non-empty array")
    if len(files) > MAX_FILES:
        raise DraftError("ALLOWED_FILES", "allowed_files must have at most %d entries" % MAX_FILES)
    content_root = project_root / project["content_root"]
    if not content_root.is_dir():
        raise DraftError("PROJECT_CONTENT_ROOT", "project content root is missing: %s" % content_root)
    resolved = [scope_file(content_root, item) for item in files]
    paths = [item["path"] for item in resolved]
    if len(set(paths)) != len(paths):
        raise DraftError("ALLOWED_FILES_DUPLICATE", "allowed_files contains duplicates")
    if sum(item["size"] for item in resolved) > MAX_TOTAL_BYTES:
        raise DraftError("ALLOWED_FILES_SIZE", "allowed_files exceed %d bytes total" % MAX_TOTAL_BYTES)
    if not any(path.lower().endswith((".md", ".txt")) for path in paths):
        raise DraftError("NO_TEXT_INPUT",
                         "allowed_files must include one .md/.txt input for the L0 intake step")

    expected = raw["expected_artifacts"]
    if not isinstance(expected, list) or len(expected) > MAX_EXPECTED:
        raise DraftError("EXPECTED_ARTIFACTS", "expected_artifacts must be an array of at most %d" % MAX_EXPECTED)
    expected_out = []
    for item in expected:
        if not isinstance(item, str) or not PLAIN_NAME_RE.match(item.strip()):
            raise DraftError("EXPECTED_ARTIFACT_NAME",
                             "expected_artifacts entries must be plain file names")
        expected_out.append(item.strip())
    if len(set(expected_out)) != len(expected_out):
        raise DraftError("EXPECTED_ARTIFACTS_DUPLICATE", "expected_artifacts contains duplicates")

    capabilities = _string_list(raw["required_capabilities"], "required_capabilities", 6, 1, 32)
    capabilities = [item.lower() for item in capabilities]
    unsupported = [item for item in capabilities if item not in LOCAL_CAPABILITIES]
    if unsupported:
        raise DraftError("CAPABILITY_NOT_LOCAL",
                         "the built-in Local adapter cannot satisfy: %s" % unsupported)

    worker = _require_str(raw["preferred_worker"], "preferred_worker", 2, 32)
    if worker.lower() != LOCAL_WORKER:
        raise DraftError("WORKER_NOT_LOCAL",
                         "preferred_worker must be %r in this stage (no online worker is started)" % LOCAL_WORKER)

    budget = raw["budget"]
    if not isinstance(budget, dict):
        raise DraftError("BUDGET_TYPE", "budget must be an object")
    if sorted(budget.keys()) != ["max_model_launches", "max_runtime_seconds"]:
        raise DraftError("BUDGET_FIELDS",
                         "budget must contain exactly max_model_launches and max_runtime_seconds")
    launches = budget["max_model_launches"]
    if not isinstance(launches, int) or isinstance(launches, bool) or launches != 0:
        raise DraftError("BUDGET_MODEL_LAUNCHES",
                         "max_model_launches must be 0: this stage executes no online model")
    runtime = budget["max_runtime_seconds"]
    if not isinstance(runtime, int) or isinstance(runtime, bool) or not (
            MIN_RUNTIME_SECONDS <= runtime <= MAX_RUNTIME_SECONDS):
        raise DraftError("BUDGET_RUNTIME",
                         "max_runtime_seconds must be %d-%d"
                         % (MIN_RUNTIME_SECONDS, MAX_RUNTIME_SECONDS))

    handoff = None
    if draft_schema == SCHEMA_V3:
        handoff = _normalize_handoff(raw.get("handoff"))
        if "file_write" not in capabilities:
            raise DraftError("HANDOFF_CAPABILITY",
                             "an online worker declaration requires the file_write capability")

    if draft_schema == SCHEMA_V2:
        workflow_raw = raw.get("workflow")
    else:
        workflow_raw = None
        if "workflow" in raw:
            raise DraftError("DRAFT_UNKNOWN_FIELD",
                             "schema v1 does not accept workflow; use %s" % SCHEMA_V2)

    workflow = None
    template = "L0_deterministic"
    policy_digest = _l0_policy_digest()
    mode = "L0"
    input_digest = _digest_files(resolved)
    if workflow_raw is not None:
        contract, policy = _bridge()
        for item in resolved:
            if not contract.is_source_path(item["path"]):
                raise DraftError(
                    "WORKFLOW_INPUT_OUTSIDE_SOURCE",
                    "workflow inputs must stay under src/tests/docs/VERSION/README.md: %s"
                    % item["path"])
        workflow, policy_digest, template = _normalize_workflow(workflow_raw, project=project)
        mode = "WORKFLOW"
        allowed_outbox = set(policy.outbox_artifacts(template))
        outside = [name for name in expected_out if name not in allowed_outbox]
        if outside:
            raise DraftError("WORKFLOW_EXPECTED_ARTIFACTS",
                             "workflow expected_artifacts must be delivery files %s; got %s"
                             % (sorted(allowed_outbox), outside))
        required_caps = set(policy.required_capabilities(template))
        missing_caps = sorted(required_caps - set(capabilities))
        if missing_caps:
            raise DraftError("WORKFLOW_CAPABILITY_MISSING",
                             "required_capabilities must include %s" % missing_caps)
        minimum = policy.min_runtime_seconds(template)
        if runtime < minimum:
            raise DraftError("WORKFLOW_RUNTIME_TOO_SMALL",
                             "max_runtime_seconds must be at least %d for %s"
                             % (minimum, template))

    engineering_id = _engineering_id(project_id, project["identity"])
    task_key = _task_key(input_digest, template, goal,
                         (workflow or {}).get("owned_files") or [], policy_digest)

    expires = parse_iso(raw["expires_at"]) if isinstance(raw["expires_at"], str) else None
    if expires is None:
        raise DraftError("EXPIRES_AT_INVALID", "expires_at must be an ISO-8601 string")
    if expires <= moment:
        raise DraftError("EXPIRES_AT_PAST", "draft already expired at %s" % iso(expires))
    if expires > moment + MAX_HORIZON:
        raise DraftError("EXPIRES_AT_HORIZON", "expires_at may be at most 7 days ahead")

    idempotency = _require_str(raw["idempotency_key"], "idempotency_key", 8, 128)
    if not IDEMPOTENCY_RE.match(idempotency):
        raise DraftError("IDEMPOTENCY_KEY_INVALID",
                         "idempotency_key must be 8-128 characters of [A-Za-z0-9._:-]")

    payload = {
        "task_id": task_id,
        "project_id": project_id,
        "project_identity": project["identity"],
        "draft_schema": draft_schema,
        "mode": mode,
        "goal": goal,
        "constraints": constraints,
        "allowed_files": resolved,
        "expected_artifacts": expected_out,
        "required_capabilities": capabilities,
        "preferred_worker": LOCAL_WORKER,
        "handoff": handoff,
        "budget": {"max_model_launches": 0, "max_runtime_seconds": runtime},
        "expires_at": iso(expires),
        "workflow": workflow,
        "template": template,
        "engineering_id": engineering_id,
        "input_digest": input_digest,
        "policy_digest": policy_digest,
        "task_key": task_key,
    }
    payload["content_sha256"] = sha256_text(canonical_json(content_of(payload)))
    payload["idempotency_key"] = idempotency
    return payload


def content_of(payload: dict) -> dict:
    """The hashable content: what the task asks for, without its label.

    v1 keeps the exact legacy field set so pending approvals created before
    N04.1 remain valid.  v2 adds the workflow selection and the unified bridge
    IDs; those fields are what a local approval actually binds.
    """
    base = {key: payload[key] for key in (
        "project_id", "project_identity", "goal", "constraints", "allowed_files",
        "expected_artifacts", "required_capabilities", "preferred_worker",
        "budget", "expires_at")}
    if payload.get("draft_schema") == SCHEMA_V3:
        base.update({"mode": payload["mode"], "handoff": payload["handoff"]})
    if payload.get("draft_schema") == SCHEMA_V4:
        # Wall-clock expiry is deliberately excluded: an idempotent retry a
        # second later must still hash to the same request.  The execution
        # deadline is bound inside ``async.deadline_seconds`` and the approval
        # expiry is separately bound in the approval document.
        base.pop("expires_at", None)
        base["async"] = payload["async"]
    if payload.get("draft_schema") == SCHEMA_V2:
        base.update({
            "workflow": payload["workflow"],
            "template": payload["template"],
            "engineering_id": payload["engineering_id"],
            "input_digest": payload["input_digest"],
            "policy_digest": payload["policy_digest"],
            "task_key": payload["task_key"],
        })
    return base


def draft_from_bytes(data: bytes) -> dict:
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DraftError("DRAFT_NOT_JSON", "draft is not valid UTF-8 JSON: %s" % exc)
    return value


def recompute_content(record: dict) -> str:
    """Recompute the content digest from a stored task row (tamper detection)."""
    payload = {
        "project_id": record["project_id"],
        "project_identity": record["project_identity"],
        "draft_schema": record.get("draft_schema") or SCHEMA,
        "mode": record.get("mode") or "L0",
        "goal": record["goal"],
        "constraints": record["constraints"],
        "allowed_files": record["allowed_files"],
        "expected_artifacts": record["expected_artifacts"],
        "required_capabilities": record["required_capabilities"],
        "preferred_worker": record["preferred_worker"],
        "budget": record["budget"],
        "expires_at": record["expires_at"],
        "workflow": record.get("workflow"),
        "template": record.get("template") or "L0_deterministic",
        "engineering_id": record.get("engineering_id") or "",
        "input_digest": record.get("input_digest") or "",
        "policy_digest": record.get("policy_digest") or "",
        "task_key": record.get("task_key") or "",
        "handoff": record.get("handoff"),
    }
    if payload["draft_schema"] == SCHEMA_V4:
        value = record.get("async")
        if value is None:
            value = json.loads(record.get("async_spec") or "null")
        payload["async"] = value
    return sha256_text(canonical_json(content_of(payload)))
