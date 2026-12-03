#!/usr/bin/env python
"""AgentHub V1.4.2 RC1.2 - F05 integrated acceptance collector (fail-closed).

Executor: WorkBuddy 子 agent（工作流 B）.

Hard rules enforced here:
  * no real model worker / no real service is ever launched by this collector;
  * a suite marked real_model=true or requires_approval=true is SKIPPED and
    recorded as NOT_VERIFIED, never disguised as an offline run;
  * categories whose full acceptance has not been implemented stay BLOCKED;
  * every executed suite gets its verbatim argv, raw stdout/stderr logged
    byte-for-byte, exit code, and log SHA-256 recorded;
  * the source tree digest is computed before and after the run with the exact
    RC1.1-compatible algorithm and must be identical (tree_unchanged).

Run only against a disposable source copy. Output directory must be new and
outside the source tree.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# Fixed temp directory inside workflow_b, never the system TEMP. It is outside
# the source tree so writing/cleaning here does not alter the tree digest.
TMP_DIR = ROOT.parent / "tmp_f05"
SCHEMA_ID = "agenthub.f05.rc12.result/1"
BASELINE_SHA256 = "8062eac75685a061ee8dca3b23ea1f149d5ca07a5c1f4925d278e3ef041534e9"
BASELINE_FILE_COUNT = 2774
EXECUTOR = "WorkBuddy 子 agent（工作流 B）"
STATUSES = ("PASS", "FAIL", "BLOCKED", "NOT_VERIFIED", "MOCK_PASS")
EXCLUDED_DIRS = {".git", "__pycache__", ".pytest_cache"}

# id, display name, checks, reason why the full category cannot pass this round
CATEGORY_DEFINITIONS = (
    ("C01", "Clean Install", (
        ("CI-01", "全新空目录安装脚本可执行且无残留前置依赖"),
        ("CI-02", "卸载后无遗留状态，二次安装结果一致"),
        ("CI-03", "安装产物清单与树摘要绑定可复算"),
    ), "全新安装/卸载闭环未在最新树逐项执行；本轮仅运行离线框架自检，保持 BLOCKED。"),
    ("C02", "Configuration Initialization", (
        ("CFG-01", "无配置文件时生成默认配置且字段完整"),
        ("CFG-02", "非法配置被拒绝且不启动真实服务"),
        ("CFG-03", "迁移后配置语义与旧契约一致"),
    ), "配置初始化各入口未在最新树逐项复核；无完整类别证据，保持 BLOCKED。"),
    ("C03", "CLI", (
        ("CLI-01", "各 CLI 子命令参数与退出码契约"),
        ("CLI-02", "离线模式不触发真实模型调用"),
        ("CLI-03", "错误路径输出可判定且不泄漏凭据"),
    ), "CLI 全量入口未在本轮最新树执行；仅有框架假进程自检，保持 BLOCKED。"),
    ("C04", "Controller", (
        ("CTL-01", "Controller 任务创建/查询/派发契约"),
        ("CTL-02", "未授权与未知模型被拒绝"),
        ("CTL-03", "并发与取消语义可复现"),
    ), "Controller 真实契约与并发未完成本轮验证；保持 BLOCKED。"),
    ("C05", "MCP", (
        ("MCP-01", "MCP 工具注册与调用契约"),
        ("MCP-02", "同一策略覆盖 MCP 与 CLI 入口"),
        ("MCP-03", "MCP 失败路径不假成功"),
    ), "MCP 服务端与工具调用未在本轮最新树逐项验证；保持 BLOCKED。"),
    ("C06", "Panel", (
        ("PAN-01", "面板 UI 与后端逐项对照"),
        ("PAN-02", "一句话任务/Fastpath/DAG 折叠/选择显示运行"),
        ("PAN-03", "失败、下载、取消、恢复路径"),
    ), "RC1.1 已明确指出面板未完成 UI/后端逐项对照，单元测试不可替代；保持 BLOCKED。"),
    ("C07", "Token-Saver", (
        ("TS-01", "重复规划与递归调用检测"),
        ("TS-02", "预算与模型档位策略一致"),
        ("TS-03", "计数型假客户端证明零真实调用"),
    ), "本轮未运行 token_saver 真实测试集（RC1.1 曾出现 1 项失败）；保持 BLOCKED。"),
    ("C08", "Local Worker", (
        ("LW-01", "Local 确定性 Worker 任务完成路径"),
        ("LW-02", "失败/超时/取消状态可判定"),
        ("LW-03", "不启动真实模型 Worker 的前提下可复现"),
    ), "Local Worker 完整生命周期未在最新树验证；保持 BLOCKED。"),
    ("C09", "Cross-Process Budget", (
        ("BUD-01", "多入口共享预算账本且无重复扣减"),
        ("BUD-02", "未知用量保持 UNKNOWN/UNCERTAIN 不自动重放"),
        ("BUD-03", "重启后保留与对账一致"),
    ), "跨进程预算仅在 RC1.1 跑过部分离线子集，本轮未重跑；保持 BLOCKED。"),
    ("C10", "Failure Recovery", (
        ("REC-01", "故障后数据可读或明确阻塞"),
        ("REC-02", "历史不被伪造"),
        ("REC-03", "修复后不引入新错误且重复失败停止"),
    ), "失败恢复闭环未在最新树验证；保持 BLOCKED。"),
    ("C11", "Cancellation", (
        ("CAN-01", "取消能唤醒等待并停止后续派发"),
        ("CAN-02", "中途终止不留悬挂进程"),
        ("CAN-03", "取消后状态可恢复"),
    ), "取消真实并发与中途终止未测试；保持 BLOCKED。"),
    ("C12", "Artifact Integrity", (
        ("ART-01", "产物 hash 与清单一致"),
        ("ART-02", "编译/功能/独立审查/业务验收分离"),
        ("ART-03", "无证据的自证通过不被接受"),
    ), "产物完整性仅做过 RC1.1 离线契约子集；本轮未重跑，保持 BLOCKED。"),
    ("C13", "Restart Recovery", (
        ("RST-01", "进程重启后任务状态重载"),
        ("RST-02", "不确定状态对账不重放"),
        ("RST-03", "旧结论失效且版本可追溯"),
    ), "重启恢复未在最新树完成完整验证；保持 BLOCKED。"),
    ("C14", "Security Policy", (
        ("SEC-01", "所有入口经同一授权策略"),
        ("SEC-02", "未知模型/未授权项目不发请求"),
        ("SEC-03", "不读取凭据、不 Push、不放宽安全条件"),
    ), "统一授权与隐私/许可人工审查未完成；本轮不放宽条件，保持 BLOCKED。"),
)


def tree_manifest(root: Path) -> tuple[str, int]:
    """Byte-for-byte identical to RC1.1 run.py::tree_manifest and tree_tools.py."""
    rows = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
        for name in sorted(files):
            p = Path(base) / name
            if p.is_symlink():
                raise ValueError("symlink is not supported: " + str(p))
            data = p.read_bytes()
            rows.append([
                p.relative_to(root).as_posix(),
                len(data),
                hashlib.sha256(data).hexdigest(),
            ])
    encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest(), len(rows)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_python(python: str) -> dict:
    """Bind every executed suite to the interpreter that actually ran it."""
    try:
        proc = subprocess.run(
            [python, "-c", "import sys;print(sys.executable);print(sys.version)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
        )
        lines = proc.stdout.decode("utf-8", errors="replace").splitlines()
        return {
            "python_executable": lines[0] if lines else None,
            "python_version": lines[1] if len(lines) > 1 else None,
            "python_probe_exit_code": proc.returncode,
        }
    except Exception as exc:  # pragma: no cover - environment failure only
        return {
            "python_executable": None,
            "python_version": None,
            "python_probe_exit_code": "probe_error: " + type(exc).__name__,
        }


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def build_categories() -> list[dict]:
    out = []
    for cid, name, checks, reason in CATEGORY_DEFINITIONS:
        out.append({
            "id": cid,
            "name": name,
            "status": "BLOCKED",
            "reason": reason,
            "checks": [
                {"id": chk_id, "description": desc, "status": "BLOCKED", "evidence_ref": None}
                for chk_id, desc in checks
            ],
            "evidence": [],
        })
    return out


def resolve_command(template: list[str], python: str) -> list[str]:
    return [python if part == "{python}" else part for part in template]


def run_suite(entry: dict, out: Path, python: str) -> dict:
    """Run one registry entry or record why it was skipped. Never launches a model."""
    test_id = entry["test_id"]
    base = {
        "test_id": test_id,
        "description": entry.get("description", ""),
        "command_template": entry["command_template"],
        "command": resolve_command(entry["command_template"], python),
        "cwd": entry.get("cwd", "."),
        "expected": entry["expected"],
        "offline": entry["offline"],
        "real_model": entry["real_model"],
        "requires_approval": entry["requires_approval"],
        "timeout_seconds": entry["timeout_seconds"],
        "dependencies": entry.get("dependencies", []),
        "execution_mode": entry.get("execution_mode", "offline_fake"),
        "control": bool(entry.get("control", False)),
        "exit_code": None,
        "raw_log_path": None,
        "raw_log_sha256": None,
        "stderr_log_path": None,
        "stderr_log_sha256": None,
        "status": "NOT_VERIFIED",
        "reason": "",
        "timed_out": False,
        "python_executable": None,
        "python_version": None,
        "python_probe_exit_code": None,
    }

    # Fail-closed guard: a real-model / approval-required suite is never auto-run.
    if entry["real_model"] or not entry["offline"] or entry["requires_approval"]:
        base["reason"] = (
            "SKIPPED by fail-closed guard: real_model=%s, offline=%s, "
            "requires_approval=%s. 真实模型/真实服务测试未经人工批准不得运行，"
            "且严禁伪装成离线测试。" % (
                entry["real_model"], entry["offline"], entry["requires_approval"])
        )
        return base

    argv = base["command"]
    cwd = (ROOT / entry.get("cwd", ".")).resolve()
    base.update(probe_python(python))
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONHASHSEED"] = "0"
    env["F05_TMP_DIR"] = str(TMP_DIR)
    stdout_log = out / (test_id + ".stdout.log")
    stderr_log = out / (test_id + ".stderr.log")
    timed_out = False
    try:
        proc = subprocess.run(
            argv, cwd=str(cwd), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=entry["timeout_seconds"], shell=False,
        )
        stdout_bytes, stderr_bytes = proc.stdout, proc.stderr
        code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        stdout_bytes = exc.stdout or b""
        stderr_bytes = exc.stderr or b""
        stdout_bytes += b"\nTIMEOUT\n"
        code = -1
        timed_out = True

    # Raw bytes to disk, unchanged.
    stdout_log.write_bytes(stdout_bytes)
    stderr_log.write_bytes(stderr_bytes)
    base.update({
        "exit_code": code,
        "raw_log_path": str(stdout_log),
        "raw_log_sha256": hashlib.sha256(stdout_bytes).hexdigest(),
        "stderr_log_path": str(stderr_log),
        "stderr_log_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
        "timed_out": timed_out,
    })

    expected_codes = entry.get("expected_exit_codes", [0])
    marker = entry.get("expected_marker")
    stdout_text = stdout_bytes.decode("utf-8", errors="replace")
    marker_ok = (marker is None) or (marker in stdout_text)
    code_ok = code in expected_codes
    status_by_marker = entry.get("status_by_marker")
    if status_by_marker:
        matched = [name for name in status_by_marker if name in stdout_text]
        if code_ok and marker_ok and not timed_out and matched:
            base["status"] = status_by_marker[matched[0]]
            if base["status"] == "NOT_VERIFIED":
                base["reason"] = (
                    "标记 %s：固定临时目录清理被环境拦截（PermissionError/sandbox），"
                    "按环境限制记为 NOT_VERIFIED，原始日志已落盘；不误判为产品 FAIL，也不伪造 PASS。"
                    % matched[0]
                )
            else:
                base["reason"] = (
                    "标记 %s：workflow_b 内固定临时目录清理成功；仅框架自检，不代表产品验收。"
                    % matched[0]
                )
        else:
            base["status"] = "FAIL"
            base["reason"] = (
                "固定临时目录场景未产生预期标记 %s，exit_code=%s，超时=%s。"
                % (list(status_by_marker), code, timed_out)
            )
    elif code_ok and marker_ok and not timed_out:
        base["status"] = entry.get("success_status", "MOCK_PASS")
        base["reason"] = "离线假进程按预期完成；以 MOCK_PASS 记录，不代表真实服务验收。"
    else:
        base["status"] = "FAIL"
        base["reason"] = (
            "exit_code=%s 不在预期 %s 内，或预期标记 %r 未出现，或超时=%s。"
            % (code, expected_codes, marker, timed_out)
        )
    if base["control"]:
        base["reason"] = "负向对照（按设计非零退出）：" + base["reason"]
    return base


def build_result(out: Path, registry: dict, historical: dict, python: str) -> dict:
    tree_before, count = tree_manifest(ROOT)
    suites = [run_suite(entry, out, python) for entry in registry["suites"]]
    tree_after, count_after = tree_manifest(ROOT)

    categories = build_categories()
    overall = "BLOCKED" if any(c["status"] == "BLOCKED" for c in categories) else "PASS"

    return {
        "schema": SCHEMA_ID,
        "executor": EXECUTOR,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": "F05 框架自检：仅离线假进程与 fixture；不启动真实模型 Worker，不访问真实服务，不读取凭据。",
        "collector_python_executable": sys.executable,
        "collector_python_version": sys.version,
        "collector_python_version_info": ".".join(str(x) for x in sys.version_info[:3]),
        "workflow_tmp_dir": str(TMP_DIR),
        "workflow_tmp_dir_in_source_tree": TMP_DIR == ROOT or ROOT in TMP_DIR.parents,
        "source_copy": str(ROOT),
        "baseline_source_tree_sha256": BASELINE_SHA256,
        "baseline_file_count": BASELINE_FILE_COUNT,
        "source_tree_sha256_before": tree_before,
        "source_tree_sha256_after": tree_after,
        "source_file_count": count,
        "source_file_count_after": count_after,
        "tree_unchanged": tree_before == tree_after and count == count_after,
        "baseline_matched": tree_before == BASELINE_SHA256 and count == BASELINE_FILE_COUNT,
        "real_model_requests": 0,
        "overall": overall,
        "categories": categories,
        "suites": suites,
        "historical_suites": historical["suites"],
        "historical_schema": historical["schema"],
        "registry_schema": registry["schema"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path,
                        help="new output directory OUTSIDE the source tree")
    parser.add_argument("--registry", type=Path, default=HERE / "suite_registry.json")
    parser.add_argument("--historical", type=Path, default=HERE / "historical_suites.json")
    parser.add_argument("--python", default=sys.executable,
                        help="interpreter used to execute offline fixtures")
    args = parser.parse_args()

    out = args.out.resolve()
    if out.exists() or out == ROOT or ROOT in out.parents:
        parser.error("output must be a new directory outside the source copy")
    out.mkdir(parents=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)

    registry = load_json(args.registry.resolve())
    historical = load_json(args.historical.resolve())
    if registry.get("schema") != "agenthub.f05.rc12.suite-registry/1":
        parser.error("unsupported registry schema")
    if historical.get("schema") != "agenthub.f05.rc12.historical-suites/1":
        parser.error("unsupported historical suites schema")

    result = build_result(out, registry, historical, args.python)
    result_path = out / "RESULTS.json"
    result_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "results": str(result_path),
        "overall": result["overall"],
        "executor": result["executor"],
        "tree_unchanged": result["tree_unchanged"],
        "baseline_matched": result["baseline_matched"],
        "tree_sha256_before": result["source_tree_sha256_before"],
        "tree_sha256_after": result["source_tree_sha256_after"],
        "file_count": result["source_file_count"],
        "real_model_requests": result["real_model_requests"],
        "suites": [{"test_id": s["test_id"], "status": s["status"],
                    "exit_code": s["exit_code"]} for s in result["suites"]],
        "blocked_categories": sum(1 for c in result["categories"] if c["status"] == "BLOCKED"),
        "not_verified_historical": sum(
            1 for h in result["historical_suites"] if h["status"] == "NOT_VERIFIED"),
    }, ensure_ascii=False))
    # Fail-closed: a gated release never returns success from this collector.
    return 0 if result["overall"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
