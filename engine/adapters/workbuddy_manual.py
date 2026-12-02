"""File handoff for a human operating WorkBuddy. Never launches a client/model.

This is an evidence transport, not an authoritative scheduler or completion
source. Imported files remain REVIEW_REQUIRED until an independent reviewer
and the existing Leader accept them.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from adapters.base import AgentAdapter, redact

IDENTITY_FIELDS = ("leader_task_id", "plan_id", "step_id", "run_id", "attempt_id", "client_id", "model_id")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _json(path, data):
    # Exclusive creation is also the duplicate submission guard.
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _safe_file(root, relative):
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError("artifact path must be a relative POSIX path")
    item = Path(relative)
    if item.is_absolute() or ".." in item.parts or ":" in relative:
        raise ValueError("artifact path escapes the handoff directory")
    resolved = (root / item).resolve()
    if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
        raise ValueError("artifact must be a regular file inside the handoff directory")
    # Refuse symlinks in every component, even when their target stays inside.
    for parent in [root / item, *(root / item).parents]:
        if parent == root:
            break
        if parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction()):
            raise ValueError("links are not accepted as handoff artifacts")
    return resolved


def prepare_handoff(root, identity, *, prompt, inputs=(), synthetic=True):
    """Create a fresh immutable request. Inputs must already be approved exports."""
    if set(identity) != set(IDENTITY_FIELDS):
        raise ValueError("complete and exact identity tuple is required")
    if any(not isinstance(v, str) or not _ID.fullmatch(v) for v in identity.values()):
        raise ValueError("invalid identity value")
    if identity["client_id"] != "workbuddy-manual":
        raise ValueError("manual handoff must declare workbuddy-manual")
    if not synthetic:
        raise ValueError("OS isolation is unverified; this handoff only accepts synthetic inputs")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt is required")
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=False)
    (root / "inputs").mkdir()
    (root / "outputs").mkdir()
    manifest = []
    for index, source in enumerate(inputs):
        source = Path(source)
        if source.is_symlink() or not source.is_file():
            raise ValueError("input must be a regular approved export")
        target = root / "inputs" / (f"{index:03d}_" + source.name)
        shutil.copyfile(source, target)
        manifest.append({"path": target.relative_to(root).as_posix(), "sha256": sha256(target)})
    request = {"schema": "agenthub.workbuddy-manual/1", "identity": identity,
               "created_at": _now(), "synthetic": True, "status": "MANUAL_REQUIRED",
               "client_source": "HUMAN_OPERATED_WORKBUDDY", "prompt": redact(prompt),
               "inputs": manifest, "model_request_parameters": {"model_id": identity["model_id"]},
               "automatic_model_launches": 0, "official_api_terminal_event": "NOT_AVAILABLE"}
    _json(root / "request.json", request)
    template = {"schema": "agenthub.workbuddy-manual-result/1", "identity": identity,
                "request_sha256": sha256(root / "request.json"), "operator": "FILL_ACTUAL_OPERATOR",
                "session_id": "UNKNOWN", "client_version": "UNKNOWN", "model_reported": "UNKNOWN",
                "client_source": "HUMAN_OPERATED_WORKBUDDY", "artifacts": [],
                "note": "List outputs/name.ext and its SHA-256; never claim automatic completion."}
    _json(root / "result.template.json", template)
    (root / "HANDOFF.md").write_text(
        "# WorkBuddy 人工交接\n\n状态：MANUAL_REQUIRED；此操作不启动模型。\n\n"
        "一次人工操作：在已登录 WorkBuddy 中新建独立任务，仅打开本目录，粘贴 request.json 的 prompt，"
        "保留原客户端权限提示；将结果保存到 outputs/，填写 result.template.json 为 result.json，"
        "填写真实 operator、session_id（取不到写 UNKNOWN）、模型和每个产物 SHA-256。\n\n"
        "使用 workbuddy_handoff.py import 回收。回收只得到 REVIEW_REQUIRED；"
        "它不是官方 API 终结事件、自动派发、MCP submission 或 Leader 接受。\n",
        encoding="utf-8")
    return {"status": "MANUAL_REQUIRED", "request_path": str(root / "request.json"),
            "request_sha256": sha256(root / "request.json"), "automatic_model_launches": 0}


def import_handoff(root, *, request_sha256):
    """Validate identity and bytes; save a one-time nonterminal receipt."""
    root = Path(root).resolve()
    if (root / "uncertain.json").exists() and not (root / "reconcile.json").exists():
        raise ValueError("UNCERTAIN requires explicit human reconcile; no automatic replay")
    if sha256(root / "request.json") != request_sha256:
        raise ValueError("request SHA-256 mismatch")
    request = _load(root / "request.json")
    result = _load(root / "result.json")
    if result.get("schema") != "agenthub.workbuddy-manual-result/1":
        raise ValueError("invalid result schema")
    if result.get("identity") != request["identity"] or result.get("request_sha256") != request_sha256:
        raise ValueError("result does not match the exact request")
    operator = result.get("operator")
    if not isinstance(operator, str) or not operator.strip() or operator.startswith("FILL_"):
        raise ValueError("actual operator identity is required")
    if result.get("client_source") != "HUMAN_OPERATED_WORKBUDDY":
        raise ValueError("manual provenance must be retained")
    for item in request["inputs"]:
        if sha256(_safe_file(root, item["path"])) != item["sha256"]:
            raise ValueError("input SHA-256 mismatch")
    artifacts = result.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError("at least one output artifact is required")
    seen = set()
    for item in artifacts:
        if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
            raise ValueError("artifact requires path and sha256")
        if not isinstance(item["path"], str) or not item["path"].startswith("outputs/") or item["path"] in seen:
            raise ValueError("outputs must be distinct files under outputs/")
        seen.add(item["path"])
        if sha256(_safe_file(root, item["path"])) != item["sha256"]:
            raise ValueError("output SHA-256 mismatch")
    receipt = {"schema": "agenthub.workbuddy-manual-receipt/1", "status": "REVIEW_REQUIRED",
               "received_at": _now(), "identity": request["identity"], "operator": redact(operator),
               "session_id": result.get("session_id") or "UNKNOWN", "client_source": result["client_source"],
               "client_version": result.get("client_version") or "UNKNOWN",
               "model_reported": result.get("model_reported") or "UNKNOWN",
               "request_sha256": request_sha256, "result_sha256": sha256(root / "result.json"),
               "artifacts": artifacts, "automatic_dispatch": False, "mcp_submission": "NOT_RUN",
               "source_authentication": "OPERATOR_ASSERTED_NOT_CLIENT_ATTESTED",
               "fixture": result.get("fixture") is True,
               "official_api_completion": "NOT_VERIFIED", "leader_accepted": False}
    _json(root / "receipt.json", receipt)
    return receipt


def mark_uncertain(root, *, actor, reason):
    if not actor.strip() or not reason.strip():
        raise ValueError("actor and reason are required")
    if (Path(root) / "receipt.json").exists():
        raise ValueError("imported evidence cannot be moved back to an uncertain handoff")
    _json(Path(root) / "uncertain.json", {"status": "UNCERTAIN", "actor": redact(actor),
                                          "reason": redact(reason), "at": _now(), "automatic_replay": False})


def reconcile_handoff(root, *, actor, note):
    if not (Path(root) / "uncertain.json").exists() or not actor.strip() or not note.strip():
        raise ValueError("an uncertain handoff, actor and evidence note are required")
    _json(Path(root) / "reconcile.json", {"actor": redact(actor), "note": redact(note),
                                          "at": _now(), "decision": "ALLOW_EXISTING_RESULT_IMPORT",
                                          "new_model_launch_authorized": False})


class WorkBuddyManualAdapter(AgentAdapter):
    adapter_id = "workbuddy-manual"
    capability_status = "MANUAL_REQUIRED"

    def probe(self):
        return self._result(status="MANUAL_REQUIRED", error_code="MANUAL_ACTION_REQUIRED",
                            error_summary="Use the file handoff tool; no automatic client invocation.")

    def dispatch(self, task):
        return self.probe()
