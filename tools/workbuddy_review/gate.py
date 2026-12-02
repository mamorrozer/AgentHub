# -*- coding: utf-8 -*-
"""Capability gate for the WorkBuddy path.

The gate is deliberately conservative: a client is ``AVAILABLE`` only when a
real (not fixture) run produced a structured success *and* the requested
artifact was verified on disk.  Everything else stays ``MANUAL_REQUIRED`` /
``BLOCKED`` / ``UNKNOWN`` and keeps its previous capability level.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .parser import parse_stream

AVAILABLE = "AVAILABLE"
DEGRADED = "DEGRADED_TEXT_ONLY"
MANUAL_REQUIRED = "MANUAL_REQUIRED"
BLOCKED = "BLOCKED"
QUOTA_BLOCKED = "QUOTA_BLOCKED"
UNKNOWN = "UNKNOWN"

MANUAL_STEPS = {
    "CLIENT_AUTH_REQUIRED": [
        "打开 WorkBuddy 桌面端并以个人账号完成登录（/login 或界面登录）。",
        "在 WorkBuddy 内确认订阅/额度状态；不要在命令行里粘贴账号密码。",
        "登录后跑一次最小任务：输出单个 answer.json，再执行本工具 verify。",
    ],
    "CLIENT_PERMISSION_REQUIRED": [
        "在桌面端手动批准该工具权限（保留交互提示，不要使用跳过审批的开关）。",
        "重跑最小任务；若仍被拒绝，记录 tool 名称后交人工处理。",
    ],
    "WORKBUDDY_CLI_NOT_FOUND": [
        "确认 WorkBuddy 桌面版已安装到默认目录，或设置 AGENTHUB_WORKBUDDY_CLI/AGENTHUB_NODE_EXE。",
        "不要从安装包里猜测命令；没有官方 headless 入口时保持人工交接。",
    ],
}


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def evaluate(discovery, transcript_text=None, *, expected_model=None,
             artifact=None, artifact_expected=None, real_run=False):
    """Return ``{status, reason_code, detail, manual_steps, ...}``.

    ``real_run`` must be True only when the transcript came from an approved
    execution.  Fixtures are always evaluated as fixtures, so a synthetic
    success can never promote the capability.
    """
    verdict = {
        "schema": "agenthub.workbuddy-review.verdict/1",
        "status": MANUAL_REQUIRED,
        "reason_code": "NO_VERIFIED_RUN",
        "detail": None,
        "client": "workbuddy",
        "real_run": bool(real_run),
        "parser": None,
        "artifact": None,
        "manual_steps": [],
        "evidence_grade": "FIXTURE" if not real_run else "REAL",
    }

    if not discovery.get("headless_ready"):
        verdict.update(status=BLOCKED, reason_code="WORKBUDDY_CLI_NOT_FOUND",
                       detail="WorkBuddy desktop CLI or Node runtime was not found")
        verdict["manual_steps"] = MANUAL_STEPS["WORKBUDDY_CLI_NOT_FOUND"]
        return verdict

    if transcript_text is None:
        verdict.update(status=MANUAL_REQUIRED, reason_code="NO_REAL_HANDSHAKE",
                       detail="客户端已安装，但没有已证实的登录/结构化成功记录")
        verdict["manual_steps"] = MANUAL_STEPS["CLIENT_AUTH_REQUIRED"]
        return verdict

    parsed = parse_stream(transcript_text, expected_model=expected_model)
    verdict["parser"] = {key: parsed.get(key) for key in
                         ("ok", "reason_code", "detail", "session_id", "model_id",
                          "event_count", "event_types", "stop_reason", "schema_variant")}

    if not parsed.get("ok"):
        code = parsed.get("reason_code") or "UNKNOWN"
        mapping = {
            "CLIENT_AUTH_REQUIRED": MANUAL_REQUIRED,
            "CLIENT_PERMISSION_REQUIRED": MANUAL_REQUIRED,
            "QUOTA_BLOCKED": QUOTA_BLOCKED,
            "INVALID_JSON_LINE": UNKNOWN,
            "NO_TERMINAL_EVENT": UNKNOWN,
            "INVALID_EVENT": UNKNOWN,
            "SESSION_MISSING": UNKNOWN,
            "MODEL_MISMATCH": UNKNOWN,
            "CLIENT_ERROR_EVENT": BLOCKED,
        }
        verdict.update(status=mapping.get(code, UNKNOWN), reason_code=code,
                       detail=parsed.get("detail"))
        verdict["manual_steps"] = MANUAL_STEPS.get(code, [])
        return verdict

    if not real_run:
        # Parsed fine, but a fixture may not promote the capability.
        verdict.update(status=MANUAL_REQUIRED, reason_code="FIXTURE_NOT_EVIDENCE",
                       detail="解析成功，但输入是测试语料，不能据此升级能力")
        return verdict

    if parsed.get("schema_variant") == "LEGACY_RESULT":
        verdict.update(status=UNKNOWN, reason_code="LEGACY_RESULT_UNVERIFIED",
                       detail="旧版 result 缺少 subtype；保留记录但不足以上调能力")
        return verdict

    artifact_status = _verify_artifact(artifact, artifact_expected)
    verdict["artifact"] = artifact_status
    if artifact_status["status"] != "VERIFIED":
        verdict.update(status=DEGRADED,
                       reason_code=artifact_status["reason_code"],
                       detail=artifact_status["detail"])
        return verdict

    verdict.update(status=AVAILABLE, reason_code="OK",
                   detail="真实结构化结果与产物校验通过")
    return verdict


def _verify_artifact(artifact, expected):
    if not expected:
        return {"status": "NOT_REQUIRED", "reason_code": "NO_ARTIFACT_EXPECTED",
                "detail": None}
    path = Path(artifact) if artifact else None
    if path is None or not path.is_file():
        return {"status": "MISSING", "reason_code": "ARTIFACT_MISSING",
                "detail": "expected artifact not found: %s" % expected}
    return {"status": "VERIFIED", "reason_code": "OK",
            "detail": "sha256=%s" % _sha256(path),
            "path": str(path), "bytes": path.stat().st_size}
