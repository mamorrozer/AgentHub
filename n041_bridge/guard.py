# -*- coding: utf-8 -*-
"""Fail-closed gate for workflow-template selection.

This is deliberately *not* a new authorization system.  It is the narrow
precondition the existing L04 Controller must see before it is allowed to build
one of the four fixed templates:

* the draft was locally approved (checked by N02 before this module is called);
* the registered project explicitly opts into lab workflow execution and
  declares itself synthetic;
* the template is one of A/B/C/D, and its generated clients are Local plus
  ``billing=virtual`` fake workers only;
* the generated workflow has no online client, no fixture client, no push
  action and no user-supplied command/action;
* the approved capabilities and runtime cover the template's fixed minimum.

Any online client, fixture transport, real-model opt-in or push path is refused
here.  A workflow template therefore cannot become a bypass around the existing
authorization/capability gate.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from n04_workflows import catalog, policy


class GuardError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def read_marker(project_root: Path) -> dict:
    path = Path(project_root) / "project.json"
    if not path.is_file():
        raise GuardError("PROJECT_NOT_REGISTERED", "project.json is missing")
    try:
        marker = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise GuardError("PROJECT_MARKER_INVALID", str(exc))
    if not isinstance(marker, dict) or marker.get("schema") != "agenthub.n02.project/1":
        raise GuardError("PROJECT_MARKER_INVALID", "unexpected project marker schema")
    if marker.get("content_root") != "files":
        raise GuardError("PROJECT_MARKER_INVALID", "content_root must be files")
    return marker


def workflow_policy(marker: dict) -> dict:
    raw = marker.get("workflow") or {}
    if not isinstance(raw, dict):
        return {}
    return {
        "enabled": bool(raw.get("enabled")),
        "synthetic": bool(raw.get("synthetic")),
        "s03_authorized": bool(raw.get("s03_authorized")),
        "fake_workers_only": bool(raw.get("fake_workers_only")),
        "allow_local_execution": bool(raw.get("allow_local_execution")),
        "templates": [str(item) for item in raw.get("templates") or []],
    }


def project_allows(marker: dict, template: str) -> dict:
    """Policy-only check usable by the N02 protocol (no L04 import needed)."""
    settings = workflow_policy(marker)
    if not settings.get("enabled"):
        return {"ok": False, "code": "WORKFLOW_PROJECT_DISABLED",
                "detail": "registered project does not opt into workflow templates"}
    s03_authorized = bool(settings.get("s03_authorized")) and settings.get("allow_local_execution")
    if not settings.get("synthetic") and not s03_authorized:
        return {"ok": False, "code": "WORKFLOW_PROJECT_NOT_SYNTHETIC",
                "detail": "workflow templates are limited to synthetic lab or S03-authorized projects"}
    if not settings.get("allow_local_execution"):
        return {"ok": False, "code": "WORKFLOW_LOCAL_EXECUTION_DISABLED",
                "detail": "project did not authorize Local test execution"}
    if template not in policy.SELECTABLE:
        return {"ok": False, "code": "WORKFLOW_TEMPLATE_NOT_SELECTABLE",
                "detail": "template %r is not selectable from a remote draft" % template}
    if settings.get("templates") and template not in settings["templates"]:
        return {"ok": False, "code": "WORKFLOW_TEMPLATE_NOT_ALLOWED",
                "detail": "project allowlist does not include %r" % template}
    return {"ok": True}


def _walk(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _push_paths(workflow: dict) -> list:
    hits = []
    for key, value in _walk(workflow):
        if str(key).lower() == "push" and value is True:
            hits.append("push=true")
    text = json.dumps(workflow, ensure_ascii=False).lower()
    for needle in ("gh release create", "git push", "push --"):
        if needle in text:
            hits.append(needle)
    return hits


def validate(task: dict, *, project_root: Path) -> dict:
    workflow_spec = task.get("workflow")
    if not isinstance(workflow_spec, dict):
        raise GuardError("WORKFLOW_MISSING", "task has no workflow selection")
    template = str(workflow_spec.get("template") or "")
    marker = read_marker(project_root)

    allowed = project_allows(marker, template)
    if not allowed.get("ok"):
        raise GuardError(allowed["code"], allowed["detail"])

    if os.environ.get("AGENTHUB_L04_ALLOW_REAL_MODEL", "").lower() in (
            "1", "true", "yes", "on"):
        raise GuardError("REAL_MODEL_OPT_IN_PRESENT",
                         "AGENTHUB_L04_ALLOW_REAL_MODEL must be unset for workflow tasks")

    workflow = catalog.build(template, task.get("goal") or "")
    from l04_collab import registry  # noqa: WPS433 - requires bootstrap

    validated = registry.validate(workflow)["workflow"]
    execution = str(validated.get("execution") or "").lower()
    if execution != "lab":
        raise GuardError("WORKFLOW_NOT_LAB", "only execution=lab is accepted by the bridge")

    clients = validated.get("clients") or []
    names = {str(item.get("client") or "").lower() for item in clients}
    if "local" not in names:
        raise GuardError("WORKFLOW_LOCAL_MISSING", "workflow must include the Local client")
    for item in clients:
        billing = str(item.get("billing") or "").lower()
        if billing in ("online", "billable", "paid", "subscription", "fixture",
                       "fake", "simulated"):
            raise GuardError("WORKFLOW_ONLINE_OR_FIXTURE_CLIENT",
                             "client %r uses billing=%r; only local+virtual is allowed"
                             % (item.get("client"), billing))
    if any(str(item.get("billing") or "").lower() == "virtual"
           for item in clients) and not bool(
               marker.get("workflow", {}).get("fake_workers_only", False)):
        raise GuardError("WORKFLOW_FAKE_WORKERS_NOT_DECLARED",
                         "project did not declare fake_workers_only")

    contract = policy.contract(template)
    if bool((validated.get("review") or {}).get("required")) != bool(
            contract["review_required"]):
        raise GuardError("WORKFLOW_REVIEW_MISMATCH",
                         "template review policy changed; refusing stale policy digest")
    pushes = _push_paths(validated)
    if pushes:
        raise GuardError("WORKFLOW_PUSH_FORBIDDEN",
                         "workflow contains a push path: %s" % ", ".join(pushes))

    owned = [str(item) for item in workflow_spec.get("owned_files") or []]
    for path in owned:
        if not policy.owned_path_allowed(template, path):
            raise GuardError("WORKFLOW_OWNERSHIP_OUTSIDE_TEMPLATE",
                             "%s is outside the %s write area" % (path, template))

    required = set(policy.required_capabilities(template))
    declared = {str(item).lower() for item in task.get("required_capabilities") or []}
    missing = sorted(required - declared)
    if missing:
        raise GuardError("WORKFLOW_CAPABILITY_MISSING",
                         "approved capabilities miss: %s" % missing)

    runtime = int((task.get("budget") or {}).get("max_runtime_seconds") or 0)
    minimum = policy.min_runtime_seconds(template)
    if runtime < minimum:
        raise GuardError("WORKFLOW_RUNTIME_TOO_SMALL",
                         "max_runtime_seconds=%d is below %s minimum %d"
                         % (runtime, template, minimum))

    if task.get("policy_digest") and task["policy_digest"] != policy.template_digest(template):
        raise GuardError("WORKFLOW_POLICY_DIGEST_MISMATCH",
                         "approved policy digest does not match the local template")

    return {
        "ok": True,
        "template": template,
        "workflow": workflow,
        "policy_digest": policy.template_digest(template),
        "level": contract["level"],
        "review_required": contract["review_required"],
        "clients": [item.get("client") for item in clients],
    }
