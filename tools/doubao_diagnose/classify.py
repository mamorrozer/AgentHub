# -*- coding: utf-8 -*-
"""Turn Doubao run facts into a fault class, capability tags and policy.

The classifier is evidence-driven: every signal keeps the exact snippet that
triggered it, so a reviewer can check the diagnosis instead of trusting a
label.  It never upgrades a capability; upgrades require a separate
recovery-verified real run.
"""

from __future__ import annotations

import json
import re

FAULTS = {
    "OK": "本次运行没有观察到故障",
    "CLIENT_AUTH_REQUIRED": "账号未登录或会话失效",
    "QUOTA_BLOCKED": "额度/速率限制",
    "SERVICE_TIMEOUT": "服务端超时或流中断",
    "SANDBOX_INIT_FAILED": "shell 沙箱初始化失败",
    "WRITE_TOOL_UNAVAILABLE": "内置写文件工具不可用",
    "ESCALATION_REJECTED": "沙箱外执行授权被拒绝",
    "PERMISSION_REQUIRED": "工具权限需要人工批准",
    "MODEL_ERROR": "模型名/参数错误",
    "ACP_PROTOCOL_INVALID": "ACP 初始化不合法",
    "INVALID_RESULT": "结果结构损坏或缺少终态",
    "PROCESS_EXIT_NONZERO": "进程非零退出，无结构化终态",
    "UNKNOWN": "无法归因",
}

# Which capability each fault degrades.  ``text`` stays available if the
# transcript actually contains text.
DEGRADES = {
    "CLIENT_AUTH_REQUIRED": ["text", "structured_output", "file_write", "shell"],
    "QUOTA_BLOCKED": ["text", "structured_output", "file_write", "shell"],
    "SERVICE_TIMEOUT": ["text", "structured_output"],
    "SANDBOX_INIT_FAILED": ["shell", "file_write"],
    "WRITE_TOOL_UNAVAILABLE": ["file_write"],
    "ESCALATION_REJECTED": ["escalation"],
    "PERMISSION_REQUIRED": ["file_write", "shell"],
    "MODEL_ERROR": ["text", "structured_output"],
    "ACP_PROTOCOL_INVALID": ["structured_output"],
    "INVALID_RESULT": ["structured_output"],
    "PROCESS_EXIT_NONZERO": ["structured_output"],
}

RETRY_POLICY = {
    "OK": "NONE",
    "CLIENT_AUTH_REQUIRED": "NEVER_AUTO",
    "QUOTA_BLOCKED": "NEVER_AUTO",
    "SERVICE_TIMEOUT": "ONE_RETRY_AFTER_RECOVERY",
    "SANDBOX_INIT_FAILED": "NEVER_AUTO",
    "WRITE_TOOL_UNAVAILABLE": "NEVER_AUTO",
    "ESCALATION_REJECTED": "NEVER_AUTO",
    "PERMISSION_REQUIRED": "NEVER_AUTO",
    "MODEL_ERROR": "ONE_RETRY_AFTER_CONFIG_CHANGE",
    "ACP_PROTOCOL_INVALID": "NEVER_AUTO",
    "INVALID_RESULT": "RECONCILE_FIRST",
    "PROCESS_EXIT_NONZERO": "RECONCILE_FIRST",
}

MANUAL_STEPS = {
    "CLIENT_AUTH_REQUIRED": ["在豆包桌面端确认已登录（auth status 只读查看）",
                             "不要在命令行粘贴账号密码或 token"],
    "QUOTA_BLOCKED": ["确认套餐额度/重置时间；不要自动购买或刷测",
                      "额度恢复前改用 Local 或人工交接"],
    "SERVICE_TIMEOUT": ["确认网络与 doubao 服务是否可用",
                        "恢复后只重跑一次最小任务并保留日志"],
    "SANDBOX_INIT_FAILED": ["重启豆包客户端以重建沙箱运行环境",
                            "若仍失败，本轮只接受文本结果，写文件任务转 Local 或人工"],
    "WRITE_TOOL_UNAVAILABLE": ["先用最小任务复测内置 Write 工具",
                               "不可用时把产物写入交给 Local 适配器或人工"],
    "ESCALATION_REJECTED": ["如确需沙箱外写入，由人工在交互界面明确批准一次",
                            "不要自动重放被拒命令"],
    "PERMISSION_REQUIRED": ["在交互界面批准工具权限", "批准后只重跑最小任务"],
    "MODEL_ERROR": ["核对该模型是否在 `agy models`/客户端模型列表中",
                    "修正配置后重跑一次"],
    "ACP_PROTOCOL_INVALID": ["保留 ACP 报文；该路径不作为自动派发依据"],
    "INVALID_RESULT": ["先对账：检查工作目录与产物，不重放",
                       "确认没有副作用后再决定是否重试"],
    "PROCESS_EXIT_NONZERO": ["先对账进程是否已部分写入产物", "确认 UNKNOWN 后再重试"],
}

_CAPABILITY_DEFAULT = {
    "text": "AVAILABLE",
    "structured_output": "AVAILABLE",
    "file_write": "AVAILABLE",
    "shell": "AVAILABLE",
    "escalation": "MANUAL_REQUIRED",
}

_SIGNAL_PATTERNS = (
    ("SANDBOX_INIT_FAILED", re.compile(r"failed to initialize sandbox sdk|sandbox init(?:ialization)? fail", re.I)),
    ("ESCALATION_REJECTED", re.compile(r"user rejected sandbox escalation|授权请求被.{0,6}拒绝", re.I)),
    ("WRITE_TOOL_UNAVAILABLE", re.compile(r"文件写入暂时不可用|write tool (?:is )?unavailable|write unavailable", re.I)),
    ("QUOTA_BLOCKED", re.compile(r"usage limit|quota|rate limit|429|resource_exhausted|余额不足|额度", re.I)),
    ("CLIENT_AUTH_REQUIRED", re.compile(r"authentication required|not logged in|login required|401|auth(?:entication)? failed", re.I)),
    ("SERVICE_TIMEOUT", re.compile(r"timed out|timeout|stream closed|econnreset|socket hang up|超时", re.I)),
    ("MODEL_ERROR", re.compile(r"model (?:not found|invalid|not supported)|unknown model|no such model|模型不存在", re.I)),
    ("ACP_PROTOCOL_INVALID", re.compile(r"ACP_INITIALIZE_INVALID|invalid params|initialize.*(?:invalid|fail)", re.I)),
    ("PROCESS_EXIT_NONZERO", re.compile(r"exit code (?!0)\d|non-zero exit", re.I)),
)


def _text_of(stdout):
    if isinstance(stdout, str):
        return stdout
    if isinstance(stdout, dict):
        chunks = []
        result = stdout.get("result")
        if isinstance(result, dict):
            content = result.get("content")
            if isinstance(content, str):
                chunks.append(content)
            elif isinstance(content, list):
                chunks.extend(str(item.get("text") or "") for item in content
                              if isinstance(item, dict))
        for key in ("errors", "blocker", "detail"):
            value = stdout.get(key)
            if value:
                chunks.append(json.dumps(value, ensure_ascii=False)
                              if not isinstance(value, str) else value)
        for artifact in stdout.get("tool_calls") or []:
            if isinstance(artifact, dict):
                chunks.append(json.dumps(artifact.get("result") or {}, ensure_ascii=False))
                chunks.append(json.dumps(artifact.get("input") or {}, ensure_ascii=False))
        return "\n".join(chunks)
    return ""


def _parse_stdout(stdout):
    if isinstance(stdout, dict):
        return stdout, None
    text = (stdout or "").strip()
    if not text:
        return None, "EMPTY_STDOUT"
    try:
        return json.loads(text), None
    except ValueError as exc:
        return None, "JSON_DECODE_ERROR: %s" % exc


def _terminal_error(document):
    if not isinstance(document, dict):
        return False
    if document.get("is_error") is True:
        return True
    subtype = document.get("subtype")
    return subtype not in (None, "success")


def diagnose(facts):
    """Return a stable diagnosis document.

    ``facts`` keys: stdout, stderr, exit_code, timed_out, expected_artifacts,
    artifact_found, previous_capabilities.
    """
    stdout = facts.get("stdout")
    stderr = facts.get("stderr") or ""
    document, parse_error = _parse_stdout(stdout)
    text = _text_of(document if document is not None else stdout)
    haystack = "\n".join([text, stderr])

    signals = []
    for code, pattern in _SIGNAL_PATTERNS:
        for match in pattern.finditer(haystack):
            snippet = match.group(0).strip()
            if snippet and snippet not in [s["snippet"] for s in signals]:
                signals.append({"code": code, "snippet": snippet[:160]})
            if len([s for s in signals if s["code"] == code]) >= 2:
                break

    observed_faults = {signal["code"] for signal in signals}
    primary = None
    if facts.get("timed_out"):
        primary = "SERVICE_TIMEOUT"
    elif document is None and parse_error == "EMPTY_STDOUT":
        exit_code = facts.get("exit_code")
        primary = ("PROCESS_EXIT_NONZERO" if isinstance(exit_code, int) and exit_code != 0
                   else "INVALID_RESULT")
    elif document is None and parse_error:
        primary = "INVALID_RESULT"
    elif isinstance(document, dict):
        subtype = document.get("subtype")
        if document.get("ok") is False and document.get("blocker") == "ACP_INITIALIZE_INVALID":
            primary = "ACP_PROTOCOL_INVALID"
        elif document.get("is_error") is True or (subtype not in (None, "success")):
            if "QUOTA_BLOCKED" in observed_faults:
                primary = "QUOTA_BLOCKED"
            elif "CLIENT_AUTH_REQUIRED" in observed_faults:
                primary = "CLIENT_AUTH_REQUIRED"
            elif "SERVICE_TIMEOUT" in observed_faults:
                primary = "SERVICE_TIMEOUT"
            elif "MODEL_ERROR" in observed_faults:
                primary = "MODEL_ERROR"
            else:
                primary = "INVALID_RESULT"
        else:
            primary = "OK"

    # A successful text result can still carry blocked write/shell attempts.
    if primary == "OK" and observed_faults:
        for candidate in ("SANDBOX_INIT_FAILED", "WRITE_TOOL_UNAVAILABLE",
                          "ESCALATION_REJECTED", "PERMISSION_REQUIRED"):
            if candidate in observed_faults:
                primary = candidate
                break

    if primary is None:
        exit_code = facts.get("exit_code")
        if not document and isinstance(exit_code, int) and exit_code != 0:
            primary = "PROCESS_EXIT_NONZERO"
        elif not document and not text:
            primary = "UNKNOWN" if facts.get("timed_out") else "PROCESS_EXIT_NONZERO"
        else:
            primary = "OK" if document else "UNKNOWN"

    capabilities = dict(_CAPABILITY_DEFAULT)
    for fault in sorted(observed_faults | ({primary} if primary in DEGRADES else set())):
        for key in DEGRADES.get(fault, []):
            capabilities[key] = "DEGRADED"
    if primary in {"CLIENT_AUTH_REQUIRED", "QUOTA_BLOCKED", "PROCESS_EXIT_NONZERO"}:
        for key in capabilities:
            capabilities[key] = "BLOCKED"
    if primary == "INVALID_RESULT":
        capabilities["structured_output"] = "UNKNOWN"
    if not text:
        capabilities["text"] = "DEGRADED" if primary == "OK" else capabilities.get("text", "UNKNOWN")

    merged = dict(facts.get("previous_capabilities") or {})
    # Merge: observed downgrades win; upgrades only when the caller proved
    # recovery with a real verification run.
    for key, value in capabilities.items():
        previous = merged.get(key)
        if previous in {"BLOCKED", "DEGRADED", "UNKNOWN"} and value == "AVAILABLE":
            if not facts.get("recovery_verified"):
                value = previous
        merged[key] = value
    capabilities = merged

    if capabilities.get("text") in {"AVAILABLE", "DEGRADED"} and not text:
        usage_profile = "UNKNOWN"
    elif capabilities.get("text") == "AVAILABLE" and capabilities.get("file_write") != "AVAILABLE":
        usage_profile = "TEXT_ONLY"
    elif capabilities.get("text") == "AVAILABLE" and capabilities.get("file_write") == "AVAILABLE":
        usage_profile = "FULL"
    elif capabilities.get("text") == "BLOCKED":
        usage_profile = "BLOCKED"
    else:
        usage_profile = "UNKNOWN"

    expected = list(facts.get("expected_artifacts") or [])
    artifact_found = facts.get("artifact_found")
    artifact_status = "NOT_REQUIRED"
    if expected and artifact_found is False:
        artifact_status = "MISSING"
        if primary == "OK":
            primary = "WRITE_TOOL_UNAVAILABLE"
            capabilities["file_write"] = "DEGRADED"
    elif expected and artifact_found is True:
        artifact_status = "PRESENT"

    return {
        "schema": "agenthub.doubao-diagnosis/1",
        "fault": primary,
        "fault_label": FAULTS.get(primary, FAULTS["UNKNOWN"]),
        "signals": signals,
        "observed_faults": sorted(observed_faults),
        "capabilities": capabilities,
        "usage_profile": usage_profile,
        "retry_policy": RETRY_POLICY.get(primary, "NEVER_AUTO"),
        "manual_steps": MANUAL_STEPS.get(primary, []),
        "artifact_status": artifact_status,
        "text_present": bool(text),
        "structured_result": bool(isinstance(document, dict) and document.get("type") == "result"),
        "parse_error": parse_error,
        "dedupe_key": "doubao:%s:%s" % (primary, "+".join(sorted(observed_faults)) or "none"),
        "detail_fingerprint": _fingerprint(haystack),
        "model_request_issued": False,
    }


def _fingerprint(text):
    """Stable 12-hex signature of the normalised failure text."""
    normal = re.sub(r"\s+", " ", (text or "")).strip().lower()
    normal = re.sub(r"0x[0-9a-f]+", "0x?", normal)
    normal = re.sub(r"\d{4,}", "<n>", normal)
    import hashlib
    return hashlib.sha256(normal.encode("utf-8")).hexdigest()[:12]
