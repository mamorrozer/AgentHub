"""Read-only client catalog for the V1.4 panel.

The panel must answer three different questions without conflating them:

* 认证 (auth): is there evidence that the client is logged in?
* 可用 (availability): installed + auth + capability + a non-zero execution budget?
* 计费来源 (billing source): who charges for this launch, and is the price known?

This module never reads credential files, never launches a client, and never
probes the network.  It reads only:
  * ``personal/clients/CAPABILITY_MATRIX.json`` (last verified snapshot)
  * ``config/quota_policy.json`` (per-project execution budget)
  * ``personal/v14/modes.py`` (which agents a mode allows)
  * an optional, explicitly-labelled fixture file for UI tests.

The fixture is enabled only when ``AGENTHUB_CLIENT_FIXTURE`` points at a JSON
file.  Fixture rows are always ``selectable=false`` and ``source=fixture`` so a
fake worker can never be scheduled and never looks like a real task.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[3]
MATRIX_FILE = WORKSPACE / "src" / "personal" / "clients" / "CAPABILITY_MATRIX.json"

ORDER = ["local", "doubao", "antigravity", "codex", "opencode", "workbuddy"]

BILLING = {
    "local": {
        "source": "本机进程内确定性执行",
        "detail": "不调用模型、不产生费用；预算单位是进程启动次数",
        "price": "0（无模型计费）",
    },
    "doubao": {
        "source": "本机 Doubao CLI 订阅/额度",
        "detail": "由 doubao CLI 账户结算；面板不读取凭据、不查询账单",
        "price": "UNKNOWN（客户端不回传单价）",
    },
    "antigravity": {
        "source": "Antigravity 账户额度",
        "detail": "由 Antigravity 订阅结算；模型单价与剩余额度不可观察",
        "price": "UNKNOWN（客户端不回传单价）",
    },
    "codex": {
        "source": "ChatGPT 订阅（需 OAuth）",
        "detail": "仅 chatgpt_oauth 登录且项目显式启用后才可调度",
        "price": "UNKNOWN（订阅制，不按次报价）",
    },
    "opencode": {
        "source": "OpenCode 免费额度",
        "detail": "已记录 QUOTA_BLOCKED；不自动购买、不自动重放",
        "price": "0（额度已耗尽，无法执行）",
    },
    "workbuddy": {
        "source": "WorkBuddy 桌面应用（人工接管）",
        "detail": "没有已证实的非交互接口，面板只做交接",
        "price": "UNKNOWN（人工操作）",
    },
}

MODEL_LABELS = {
    "client-default": "客户端默认（推荐）",
    "gemini-4-hydrogen-medium": "Gemini Hydrogen · medium",
    "gemini-4-hydrogen-high": "Gemini Hydrogen · high",
    "gemini-4-neon-high": "Gemini Neon · high",
    "claude-sonnet-5-5-medium": "Claude Sonnet 5.5 · medium",
    "codex-local": "Codex 本机默认",
}

EFFORTS = {
    "doubao": [
        {"id": "low", "label": "low（已验证）", "verified": True},
        {"id": "medium", "label": "medium（未验证）", "verified": False},
        {"id": "high", "label": "high（未验证）", "verified": False},
    ],
    "codex": [
        {"id": "low", "label": "low", "verified": False},
        {"id": "medium", "label": "medium", "verified": False},
        {"id": "high", "label": "high", "verified": False},
    ],
    "antigravity": [],
    "local": [],
}


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def _matrix() -> dict:
    return _read_json(MATRIX_FILE, {"clients": []})


def _policy() -> dict:
    try:
        from personal import quota
        return quota.load_policy()
    except Exception:  # noqa: BLE001 - policy unavailable must stay UNKNOWN
        return {}


def _active_data_root() -> Path | None:
    try:
        import agenthub_data_root
        root = agenthub_data_root.resolve("runtime")
        return root if root.is_dir() else None
    except Exception:  # noqa: BLE001
        return None


def _parse_iso_utc(raw: str | None) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _data_root_evidence(agent: str, data_root: Path | None) -> dict:
    if data_root is None or agent == "local":
        return {}
    aliases = ("antigravity-cli", "antigravity") if agent == "antigravity" else (agent,)
    providers_doc = _read_json(data_root / "config" / "providers.local.json", {})
    providers = providers_doc.get("providers") if isinstance(providers_doc, dict) else {}
    pin_entry = {}
    if isinstance(providers, dict):
        for key in aliases:
            if isinstance(providers.get(key), dict):
                pin_entry = providers[key]
                break

    probe_doc = _read_json(data_root / "evidence" / "runtime" / f"{agent}.json", {})
    if not probe_doc and agent == "antigravity":
        probe_doc = _read_json(data_root / "evidence" / "runtime" / "antigravity.json", {})

    pin_exe = str(pin_entry.get("executable") or "").strip()
    pin_sha = str(pin_entry.get("executable_sha256") or "").strip().lower()
    probe_ok = bool(isinstance(probe_doc, dict) and probe_doc.get("ok") is True)
    probe_sha = str(probe_doc.get("executable_sha256") or "").strip().lower()
    probe_exe = str(probe_doc.get("executable") or "").strip()
    probe_ver = str(probe_doc.get("version_parsed") or "").strip()
    pin_matches_probe = bool(pin_sha and probe_ok and (not probe_sha or probe_sha == pin_sha))
    exe_path = pin_exe or probe_exe
    exe_exists = bool(exe_path and Path(exe_path).is_file())

    leases_doc = _read_json(data_root / "config" / "owner_leases.json", {})
    leases = leases_doc.get("leases") if isinstance(leases_doc, dict) else []
    now = datetime.now(timezone.utc)
    active_leases = 0
    if isinstance(leases, list):
        for lease in leases:
            if not isinstance(lease, dict) or lease.get("revoked"):
                continue
            allowed = {str(p).strip().lower() for p in (lease.get("allowed_providers") or [])}
            if not (allowed & set(aliases)):
                continue
            exp = _parse_iso_utc(lease.get("expires_at"))
            if exp is not None and exp > now:
                active_leases += 1

    return {
        "installed": exe_exists or pin_matches_probe,
        "probed": pin_matches_probe and exe_exists,
        "version": probe_ver or "UNKNOWN",
        "executable": exe_path or "UNKNOWN",
        "active_leases": active_leases,
    }


def _auth_view(agent: str, entry: dict) -> dict:
    status = str(entry.get("real_status") or entry.get("status") or "").upper()
    evidence = str(entry.get("login_evidence") or "").strip()
    if agent == "local":
        return {"state": "NOT_REQUIRED", "label": "无需认证", "evidence": "进程内执行"}
    if status == "VERIFIED" and evidence:
        return {"state": "VERIFIED", "label": "已登录（有历史证据）",
                "evidence": "CAPABILITY_MATRIX.real_status=VERIFIED + login_evidence"}
    if status == "VERIFIED":
        return {"state": "VERIFIED", "label": "已登录（快照）",
                "evidence": "CAPABILITY_MATRIX.real_status=VERIFIED"}
    if status in {"MANUAL_REQUIRED"}:
        return {"state": "MANUAL", "label": "需人工登录/接管",
                "evidence": "CAPABILITY_MATRIX.real_status=MANUAL_REQUIRED"}
    if status in {"NO_SESSION_CONTEXT", "SESSION_EXPIRED", "AUTH_UNAVAILABLE"}:
        return {"state": "UNAVAILABLE", "label": "未认证/无会话", "evidence": status}
    if status.startswith("BLOCKED"):
        return {"state": "BLOCKED", "label": "被客户端阻断", "evidence": status}
    return {"state": "UNKNOWN", "label": "认证状态 UNKNOWN", "evidence": status or "无快照"}


def _budget_for(policy: dict, agent: str) -> dict:
    entry = ((policy.get("budgets") or {}).get(agent) or {})
    execute = entry.get("execute", 0)
    try:
        execute = int(execute)
    except (TypeError, ValueError):
        execute = 0
    if agent == "local":
        return {"execute": -1, "label": "不限（确定性进程）", "authorized": True}
    if execute < 0:
        return {"execute": -1, "label": "不限", "authorized": True}
    if execute == 0:
        return {"execute": 0, "label": "0 次（预算未授权）", "authorized": False}
    return {"execute": execute, "label": "%d 次（执行预算）" % execute, "authorized": True}


def _capability(entry: dict) -> str:
    verified = entry.get("verified") or {}
    if verified.get("execute"):
        return "EXECUTE_VERIFIED"
    if entry.get("installed"):
        return "INSTALLED_ONLY"
    return "NOT_INSTALLED"


def _models_for(policy: dict, agent: str, mode: str) -> list[dict]:
    catalog = list(((policy.get("model_catalog") or {}).get(agent) or []))
    if agent == "local":
        return []
    allowed = []
    try:
        from personal.v14 import modes
        allowed = list(modes.get(mode).get("allowed_models") or [])
    except Exception:  # noqa: BLE001
        allowed = []
    rows = []
    for mid in catalog:
        # doubao's real per-step value must stay empty: modes.py only allows the
        # literal label "doubao (客户端默认模型)", so a concrete id would be a
        # spurious MODEL_INVALID violation.
        value = "" if agent == "doubao" and mid == "client-default" else mid
        ok = (mid == "client-default") or (mid in allowed) or any(
            p.startswith("*") and p.endswith("*") and mid.startswith(p.strip("*")) for p in allowed)
        if agent == "doubao":
            ok = mid == "client-default"
        rows.append({"id": value, "raw": mid, "label": MODEL_LABELS.get(mid, mid),
                     "allowed": bool(ok)})
    return rows


def _selectable(agent: str, status: str, auth: dict, budget: dict, mode: str) -> tuple[bool, str]:
    if agent == "local":
        return True, ""
    allowed = False
    try:
        from personal.v14 import modes
        allowed = agent in modes.get(mode).get("allowed_agents")
    except Exception:  # noqa: BLE001
        pass
    if not allowed:
        return False, "当前 %s 模式不允许该客户端" % mode
    if status.startswith("BLOCKED") or status in {"MANUAL_REQUIRED", "NO_SESSION_CONTEXT"}:
        return False, "客户端状态为 %s" % status
    if auth["state"] not in {"VERIFIED", "NOT_REQUIRED"}:
        return False, "认证不可用：%s" % auth["label"]
    if not budget["authorized"]:
        return False, "执行预算为 0；需在项目预算中显式授权"
    return True, ""


def catalog(mode: str = "balanced") -> dict:
    matrix = _matrix()
    policy = _policy()
    data_root = _active_data_root()
    by_agent = {}
    for row in matrix.get("clients") or []:
        agent = str(row.get("agent") or "").strip().lower()
        if agent:
            by_agent[agent] = row

    rows = []
    seen = set()
    for agent in ORDER + [a for a in by_agent if a not in ORDER]:
        entry = by_agent.get(agent) or {}
        seen.add(agent)
        status = str(entry.get("real_status") or entry.get("status") or "UNDEFINED").upper()
        auth = _auth_view(agent, entry)
        budget = _budget_for(policy, agent)
        capability = _capability(entry)
        installed = bool(entry.get("installed"))
        version = entry.get("version") or "UNKNOWN"
        executable = entry.get("executable") or "UNKNOWN"
        dr = _data_root_evidence(agent, data_root)
        if dr:
            if not installed and dr.get("installed"):
                installed = True
            if version == "UNKNOWN" and dr.get("version") and dr["version"] != "UNKNOWN":
                version = dr["version"]
            if executable == "UNKNOWN" and dr.get("executable") and dr["executable"] != "UNKNOWN":
                executable = dr["executable"]
            if capability == "NOT_INSTALLED" and dr.get("probed"):
                capability = "CLI_LEASE_READY" if dr.get("active_leases", 0) > 0 else "INSTALLED_ONLY"
            if dr.get("probed") and auth["state"] == "UNKNOWN":
                if dr.get("active_leases", 0) > 0:
                    auth = {
                        "state": "CLI_LEASED",
                        "label": "本机 CLI 已钉扎（%d 条有效工程租约）" % dr["active_leases"],
                        "evidence": "providers.local.json + evidence/runtime + owner_leases",
                    }
                else:
                    auth = {
                        "state": "CLI_PINNED",
                        "label": "本机 CLI 已钉扎（v%s，未签发工程租约）" % version,
                        "evidence": "providers.local.json + evidence/runtime",
                    }
        selectable, block_reason = _selectable(agent, status, auth, budget, mode)
        if dr.get("probed") and not selectable:
            if dr.get("active_leases", 0) > 0:
                block_reason = "全局面板在线 Worker 未启用（已授权工程请用 CLI：provider-setup.cmd run）"
            else:
                block_reason = "全局面板在线 Worker 未启用（新工程请用 CLI：provider-setup.cmd run 授权）"
        models = _models_for(policy, agent, mode)
        if agent == "doubao":
            # The effective CLI default is a machine setting, not a per-step model.
            observed = os.environ.get("AGENTHUB_DOUBAO_MODEL", "seed-lite-7b")
            models = [{"id": "", "raw": "client-default",
                       "label": "客户端默认（当前 %s）" % observed, "allowed": True}]
        rows.append({
            "agent": agent,
            "label": {"local": "Local", "doubao": "豆包", "antigravity": "Antigravity",
                      "codex": "Codex", "opencode": "OpenCode",
                      "workbuddy": "WorkBuddy"}.get(agent, agent),
            "status": status,
            "capability": capability,
            "installed": installed,
            "version": version,
            "executable": executable,
            "auth": auth,
            "budget": budget,
            "billing": BILLING.get(agent, {
                "source": "UNKNOWN（未登记计费来源）",
                "detail": "面板没有该客户端的计费元数据",
                "price": "UNKNOWN",
            }),
            "models": models,
            "reasoning_efforts": EFFORTS.get(agent, []),
            # Online verification is a separate fact from auth/install.  This
            # preview never dispatched a real online task, so only the local
            # deterministic path may claim verification.
            "online_verified": agent == "local",
            "verification": {
                "online": agent == "local",
                "label": "离线确定性已验证" if agent == "local" else "未在线验证",
                "evidence": ("Local 子进程路径由 F05/Panel 实测"
                             if agent == "local"
                             else "首发预览未执行真实在线派发；历史登录快照不等于在线验证"),
            },
            "selectable": selectable,
            "block_reason": block_reason,
            "source": "CAPABILITY_MATRIX + quota_policy",
            "fixture": False,
        })

    fixture_path = os.environ.get("AGENTHUB_CLIENT_FIXTURE", "").strip().strip('"')
    if fixture_path and Path(fixture_path).is_file():
        doc = _read_json(Path(fixture_path), {})
        items = doc.get("clients") if isinstance(doc, dict) else doc
        for item in items or []:
            if not isinstance(item, dict):
                continue
            agent = str(item.get("agent") or item.get("name") or "").strip().lower()
            if not agent or agent in seen:
                continue
            rows.append({
                "agent": agent,
                "label": item.get("label") or agent,
                "status": str(item.get("status") or "FIXTURE_ONLINE").upper(),
                "capability": "FIXTURE",
                "installed": bool(item.get("installed", True)),
                "version": item.get("version") or "fixture",
                "executable": "fixture",
                "auth": {"state": item.get("auth_state") or "FIXTURE",
                         "label": item.get("auth") or "模拟认证（仅测试）",
                         "evidence": "AGENTHUB_CLIENT_FIXTURE"},
                "budget": {"execute": -1, "label": "测试夹具（不调度）", "authorized": False},
                "billing": {"source": item.get("billing") or "测试夹具，不产生费用",
                            "detail": "仅用于验证 UI 状态渲染，不可执行",
                            "price": item.get("price") or "0（测试）"},
                "models": [{"id": "", "raw": "fixture", "label": "不可调度",
                            "allowed": False}],
                "reasoning_efforts": [],
                "online_verified": False,
                "verification": {"online": False, "label": "未在线验证",
                                 "evidence": "测试夹具，不代表真实客户端"},
                "selectable": False,
                "block_reason": "测试夹具：只验证状态，不允许调度",
                "source": "AGENTHUB_CLIENT_FIXTURE",
                "fixture": True,
            })

    return {
        "schema": "agenthub.panel.client-catalog/1",
        "mode": mode,
        "clients": rows,
        "model_note": "模型清单只是命令行可选项；实际模型以客户端回执为准，未回执写 UNKNOWN。",
        "billing_note": "计费来源来自本地登记；单价与剩余额度不可观察时保持 UNKNOWN，不自动购买。",
        "auth_note": "认证状态来自 CAPABILITY_MATRIX 的最后快照，不代表此刻可直接调用；面板不读取凭据文件。",
        "fixture_active": bool(fixture_path),
    }
