# -*- coding: utf-8 -*-
"""WorkBuddy CN readiness discovery, model matching, and canary planning (R17-A10).

Strictly read-only and credential-free:
* Never reads, logs, or transmits tokens, cookies, API keys, or account files.
* Never modifies existing proxy accounts or WorkBuddy client settings.
* Never triggers unauthorized model generation.
* Keeps ``enabled=False`` and ``real_status="NOT_PROVEN"`` until an
  owner-approved canary succeeds.
* Explicitly separates **Model-only** (text/JSON API without built-in agent
  file editing) from **Agent Runtime** (official Headless CLI with tools and
  permission controls).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .workbuddy_headless import discover_workbuddy_cn_cli

READINESS_SCHEMA = "agenthub.workbuddy.cn-readiness/1"
CANARY_PLAN_SCHEMA = "agenthub.workbuddy.cn-canary-plan/1"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_CANDIDATE_MODELS = ("hy4flash", "deepseek-v4.1-flash")


def _validate_loopback_url(base_url: str) -> tuple[bool, str, str]:
    parsed = urllib.parse.urlparse(str(base_url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        return False, "INVALID_ENDPOINT_SCHEME", ""
    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        return False, "NON_LOOPBACK_ENDPOINT_REJECTED", ""
    clean = base_url.rstrip("/")
    return True, "OK", clean


def probe_local_openai_models(base_url="http://127.0.0.1:8790", *, timeout=3.0):
    """Query a local loopback OpenAI-compatible ``/v1/models`` endpoint.

    Uses a no-proxy opener (local HTTP_PROXY settings intercept localhost on
    Windows) and sends zero authentication headers.  Explicitly classifies the
    HTTP proxy surface as ``model_only`` (not an Agent Runtime).
    """
    ok, reason, clean = _validate_loopback_url(base_url)
    result = {
        "schema": "agenthub.workbuddy.proxy-discovery/1",
        "reachable": False,
        "reason_code": reason,
        "endpoint": clean or str(base_url or ""),
        "execution_form": "model_only",
        "supports_agent_file_edit": False,
        "credentials_used": False,
        "models": [],
        "model_metadata": {},
        "realm": "UNKNOWN",
        "cost_status": "UNKNOWN",
        "zero_cost_assumed": False,
    }
    if not ok:
        return result

    url = clean + ("/models" if clean.endswith("/v1") else "/v1/models")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=float(timeout)) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        result["reason_code"] = "HTTP_%d" % exc.code
        return result
    except (urllib.error.URLError, TimeoutError, OSError):
        result["reason_code"] = "LOCAL_PROXY_UNREACHABLE"
        return result

    if status != 200:
        result["reason_code"] = "HTTP_%d" % status
        return result
    try:
        payload = json.loads(body)
    except ValueError:
        result["reason_code"] = "INVALID_MODELS_JSON"
        return result
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        result["reason_code"] = "INVALID_MODELS_PAYLOAD"
        return result

    models = []
    metadata = {}
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        if model_id not in models:
            models.append(model_id)
        entry = {"owned_by": str(item.get("owned_by") or "UNKNOWN")}
        if "credits" in item and item["credits"] is not None:
            entry["reported_credits"] = str(item["credits"])
        else:
            entry["reported_credits"] = "UNKNOWN"
        metadata[model_id] = entry

    result["reachable"] = True
    result["reason_code"] = "OK"
    result["models"] = models
    result["model_metadata"] = metadata
    if payload.get("realm"):
        result["realm"] = str(payload["realm"])
    return result


def match_candidate_models(available_models, requested_models=None, *,
                           default_candidates=DEFAULT_CANDIDATE_MODELS):
    """Exact-match candidate models against discovered models (no alias guessing)."""
    available = [str(m).strip() for m in (available_models or []) if str(m).strip()]
    available_set = set(available)
    targets = [
        str(m).strip()
        for m in (requested_models if requested_models is not None else default_candidates)
        if str(m).strip()
    ]
    matched = [m for m in targets if m in available_set]
    missing = [m for m in targets if m not in available_set]
    return {
        "requested": targets,
        "matched": matched,
        "missing": missing,
        "available_models": available,
        "all_matched": bool(targets) and not missing,
        "cost_status": "UNKNOWN",
        "zero_cost_assumed": False,
    }


def assess_workbuddy_cn_readiness(*, install_root=None, node_executable=None,
                                  proxy_url="http://127.0.0.1:8790",
                                  probe_proxy=True, proxy_timeout=3.0,
                                  requested_models=None):
    """Assess WorkBuddy CN execution readiness across routes and execution forms."""
    cli = discover_workbuddy_cn_cli(
        install_root=install_root,
        node_executable=node_executable,
    )
    if probe_proxy:
        proxy = probe_local_openai_models(proxy_url, timeout=proxy_timeout)
    else:
        proxy = {
            "schema": "agenthub.workbuddy.proxy-discovery/1",
            "reachable": False,
            "reason_code": "PROBE_SKIPPED",
            "endpoint": str(proxy_url or ""),
            "execution_form": "model_only",
            "supports_agent_file_edit": False,
            "credentials_used": False,
            "models": [],
            "model_metadata": {},
            "realm": "UNKNOWN",
            "cost_status": "UNKNOWN",
            "zero_cost_assumed": False,
        }
    model_match = match_candidate_models(
        proxy.get("models") or [],
        requested_models=requested_models,
    )
    return {
        "schema": READINESS_SCHEMA,
        "client_id": "workbuddy-cn",
        "region": "CN",
        "default_enabled": False,
        "real_status": "NOT_PROVEN",
        "owner_approval_required": True,
        "routes": {
            "official_headless_cli": {
                "recommended_for": ["agent_runtime", "model_only"],
                "execution_forms": ["model_only", "agent_runtime"],
                "supports_agent_file_edit": True,
                "available": bool(cli.get("available")),
                "reason_code": cli.get("reason_code"),
                "app_version": cli.get("app_version"),
                "dependencies_present": bool(cli.get("dependencies_present")),
                "reuses_broker_and_policy": True,
                "live_execution_verified": False,
            },
            "acp": {
                "recommended_for": [],
                "execution_forms": ["agent_runtime"],
                "supports_agent_file_edit": True,
                "available": False,
                "reason_code": "ACP_INITIALIZE_UNPROVEN",
                "live_execution_verified": False,
            },
            "local_http_proxy": {
                "recommended_for": ["model_only_discovery", "model_only"],
                "execution_forms": ["model_only"],
                "supports_agent_file_edit": False,
                "available": bool(proxy.get("reachable")),
                "reason_code": proxy.get("reason_code"),
                "endpoint": proxy.get("endpoint"),
                "live_execution_verified": False,
            },
        },
        "cli_discovery": cli,
        "proxy_discovery": proxy,
        "model_match": model_match,
    }


def build_canary_plan(*, model, execution_form="model_only", cli_discovery=None,
                      proxy_url="http://127.0.0.1:8790"):
    """Build an explicit, owner-approvable single-launch canary plan.

    Never executes a model call; returns the exact approval parameters so the
    owner can authorize one bounded canary per execution form.
    """
    model_id = str(model or "").strip()
    if not model_id or model_id.upper() == "UNKNOWN":
        raise ValueError("canary plan requires an explicit concrete model id")
    if execution_form not in {"model_only", "agent_runtime"}:
        raise ValueError("execution_form must be 'model_only' or 'agent_runtime'")

    tools_arg = "" if execution_form == "model_only" else "Read,Edit,Write"
    cli_entry_preview = (
        "%LOCALAPPDATA%\\Programs\\WorkBuddy\\versions\\<ver>\\resources\\"
        "app.asar.unpacked\\cli\\dist\\codebuddy-lite-wb.mjs"
    )
    if isinstance(cli_discovery, dict) and cli_discovery.get("app_version"):
        ver = str(cli_discovery["app_version"])
        if ver != "legacy":
            cli_entry_preview = (
                "%LOCALAPPDATA%\\Programs\\WorkBuddy\\versions\\" + ver
                + "\\resources\\app.asar.unpacked\\cli\\dist\\codebuddy-lite-wb.mjs"
            )

    if execution_form == "model_only":
        prompt_summary = (
            "Single-turn structured JSON arithmetic reply with --tools \"\" "
            "(no filesystem or shell tools)."
        )
        success_criteria = [
            "Host broker records launch and exit code 0 within 60s.",
            "stream-json emits init + assistant + result(subtype=success, is_error=false).",
            "Reported model matches requested model and JSON schema validates.",
            "usage_update / result.usage recorded honestly (missing credits stay unknown).",
        ]
    else:
        prompt_summary = (
            "Write outputs/artifact.json inside isolated attempt work_dir only, "
            "using --permission-mode default and --tools Read,Edit,Write."
        )
        success_criteria = [
            "Host broker records launch and exit code 0 within 60s.",
            "outputs/artifact.json exists, matches ARTIFACT_SCHEMA, and sha256 verifies.",
            "No permission bypass flags used; any interactive denial maps to MANUAL_REQUIRED.",
            "usage_update / result.usage recorded honestly (missing credits stay unknown).",
        ]

    tools_argv = ["--tools="] if execution_form == "model_only" else ["--tools", tools_arg]
    return {
        "schema": CANARY_PLAN_SCHEMA,
        "client_id": "workbuddy-cn",
        "region": "CN",
        "execution_form": execution_form,
        "route": "official_headless_cli",
        "secondary_model_only_proxy": str(proxy_url or "") if execution_form == "model_only" else None,
        "model": model_id,
        "owner_approval_required": True,
        "approved": False,
        "default_enabled_until_proven": False,
        "real_status_before_canary": "NOT_PROVEN",
        "budget": {
            "max_launches": 1,
            "retry": "FORBIDDEN",
            "timeout_seconds": 60,
        },
        "cost_policy": {
            "paid_fallback": False,
            "zero_cost_assumed": False,
            "credit_accounting": "client_report_credits_or_unknown",
        },
        "security_boundaries": {
            "reads_credentials": False,
            "bypasses_permissions": False,
            "modifies_proxy_accounts": False,
            "permission_mode": "default",
            "tools": tools_arg,
            "product_identity_verified": True,
            "host_broker_required": True,
        },
        "argv_preview": [
            "node.exe",
            cli_entry_preview,
            "-p",
            "<single-line-canary-prompt>",
            "--output-format",
            "stream-json",
            "--permission-mode",
            "default",
        ] + tools_argv + [
            "--model",
            model_id,
        ],
        "prompt_summary": prompt_summary,
        "success_criteria": success_criteria,
        "abort_criteria": [
            "CLIENT_AUTH_REQUIRED -> transition to MANUAL_REQUIRED (human /login needed).",
            "CLIENT_QUOTA_EXHAUSTED -> transition to BLOCKED (never auto-pay).",
            "CLIENT_PERMISSION_REQUIRED -> transition to MANUAL_REQUIRED (never add -y).",
            "MODEL_MISMATCH or PRODUCT_IDENTITY_MISMATCH -> fail closed.",
        ],
    }
