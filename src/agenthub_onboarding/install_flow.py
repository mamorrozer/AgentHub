# -*- coding: utf-8 -*-
"""Bounded installer: per-step timeout, live progress, checkpoint resume.

It reuses the shipped builder (``src/agenthub_install``): venv creation,
provenance recording and the offline wheel install are the same steps the
release already ships - what changes here is the deadline, the progress output,
the failure attribution and the guarantee that a timeout only stops the child
tree this installer started.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from . import SCHEMA_INSTALL_STEP, paths_probe, proc, support

STEPS = ("python", "venv", "provenance", "deps", "doctor")
STEP_LABELS = {
    "python": "解释器与支持矩阵",
    "venv": "创建独立 .venv",
    "provenance": "记录 venv 来源",
    "deps": "离线安装依赖（wheels）",
    "doctor": "环境自检 doctor",
}


def _checkpoint_path(root: Path) -> Path:
    return root / ".af04_state" / "install_checkpoint.json"


def load_checkpoint(root: Path) -> dict:
    try:
        doc = json.loads(_checkpoint_path(root).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(root: Path, doc: dict) -> None:
    path = _checkpoint_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _say(text: str) -> None:
    print(text, flush=True)


def run(root, *, python: str | None = None, timeout_base: float = 300.0,
        with_deps: bool = False, resume: bool = True, fresh: bool = False,
        allow_unverified: bool = False, doctor: bool = True) -> dict:
    root = Path(root).resolve()
    log_dir = root / ".af04_state" / "logs"
    started_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    ckpt = {} if fresh else load_checkpoint(root)
    done = {s.get("step"): s for s in ckpt.get("steps") or [] if s.get("status") in ("OK", "SKIP")}
    steps: list[dict] = []

    def record(step: str, status: str, **extra) -> dict:
        row = {"schema": SCHEMA_INSTALL_STEP, "step": step, "label": STEP_LABELS.get(step, step),
               "status": status, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        row.update(extra)
        steps.append(row)
        # keep the newest record per step in the checkpoint
        keep = [s for s in (ckpt.get("steps") or []) if s.get("step") != step]
        keep.append(row)
        ckpt.update({"schema": "agenthub.onboarding.install-checkpoint/1",
                     "root": str(root), "started_at": started_at, "steps": keep,
                     "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        _save(root, ckpt)
        return row

    _say("== AgentHub 安装（AF04 受控安装，%d 步）==" % len(STEPS))

    # 0) facts the user must see before anything is written
    version = paths_probe.version_facts(root)
    _say("  版本   : %s  build %s" % (version["version"], version["build_id"]))
    _say("  安装位置: %s  [%s]" % (root, paths_probe.path_profile(root)["label"]))
    _say("  日志   : %s" % log_dir)

    # 1) python
    _say("[1/%d] %s ..." % (len(STEPS), STEP_LABELS["python"]))
    interp = support.discover(root, prefer=python)
    chosen = interp.get("explicit") if python else interp.get("verified")
    gate = support.gate(chosen, allow_unverified=allow_unverified)
    if not gate.get("ok") and allow_unverified:
        chosen = interp.get("unverified")
        gate = support.gate(chosen, allow_unverified=True)
    if not gate.get("ok"):
        row = record("python", "FAIL", code=gate.get("code"), detail=gate.get("message"))
        _say("      FAIL %s" % gate.get("code"))
        _say("      %s" % gate.get("message"))
        _say("      处理: %s" % gate.get("fix"))
        return _finish(root, steps, False, gate.get("code"), gate.get("message"), gate.get("fix"))
    if gate.get("warning"):
        _say("      WARN %s" % gate["warning"])
    base = chosen.get("exe") or chosen.get("executable")
    _say("      OK %s  Python %s  [%s]" % (base, chosen.get("v"), (chosen.get("support") or {}).get("state")))
    record("python", "OK", detail="%s %s" % (base, chosen.get("v")),
           python=chosen.get("v"), family=chosen.get("family"),
           gate=gate.get("code"))

    # 2) venv
    if resume and "venv" in done and paths_probe.venv_state(root)["present"]:
        _say("[2/%d] %s ... SKIP（断点续装：已存在）" % (len(STEPS), STEP_LABELS["venv"]))
        record("venv", "SKIP", detail="resume")
    else:
        _say("[2/%d] %s ..." % (len(STEPS), STEP_LABELS["venv"]))
        venv = root / ".venv"
        if venv.exists():
            backup = root / (".venv.previous-%s" % time.strftime("%Y%m%d%H%M%S"))
            try:
                venv.rename(backup)
                _say("      旧 venv 已隔离: %s" % backup.name)
            except OSError as exc:
                row = record("venv", "FAIL", code="E_VENV_BUSY", detail=str(exc))
                return _finish(root, steps, False, "E_VENV_BUSY",
                               "旧 .venv 无法重命名（可能被其它进程占用）：%s" % exc,
                               "关闭占用 .venv 的进程（资源管理器/编辑器/其它 AgentHub 实例），再 --resume")
        res = proc.run_bounded([base, "-m", "venv", str(venv)], cwd=root,
                               timeout=timeout_base, label="venv", log_dir=log_dir)
        vpy = root / ".venv" / "Scripts" / "python.exe"
        if not res["ok"] or not vpy.is_file():
            code, message, fix = _explain_step("venv", res)
            record("venv", "FAIL", code=code, detail=message, log=res.get("log"),
                   tail=res.get("tail", "")[-400:], kill=res.get("kill"))
            _say("      FAIL %s  (%.1fs)" % (code, res["duration_ms"] / 1000.0))
            _say("      %s" % message)
            _say("      处理: %s" % fix)
            return _finish(root, steps, False, code, message, fix)
        _say("      OK (%.1fs)  %s" % (res["duration_ms"] / 1000.0, vpy))
        record("venv", "OK", duration_ms=res["duration_ms"], log=res.get("log"))

    # 3) provenance
    vpy = root / ".venv" / "Scripts" / "python.exe"
    _say("[3/%d] %s ..." % (len(STEPS), STEP_LABELS["provenance"]))
    res = proc.run_bounded([base, "-B", "-X", "utf8", str(root / "scripts" / "install_bootstrap.py"),
                            "--root", str(root), "--base", base], cwd=root, timeout=min(180.0, timeout_base),
                           env={"PYTHONPATH": str(root / "src")}, label="provenance", log_dir=log_dir)
    if not res["ok"]:
        code, message, fix = _explain_step("provenance", res)
        record("provenance", "FAIL", code=code, detail=message, log=res.get("log"))
        _say("      FAIL %s  %s" % (code, message))
        _say("      处理: %s" % fix)
        return _finish(root, steps, False, code, message, fix)
    _say("      OK (%.1fs)" % (res["duration_ms"] / 1000.0))
    record("provenance", "OK", duration_ms=res["duration_ms"], log=res.get("log"))

    # 4) deps
    wheels = root / "wheels"
    if not with_deps and not list(wheels.glob("*.whl")):
        record("deps", "FAIL", detail="offline wheels missing", code="E_WHEELS_MISSING")
        return _finish(root, steps, False, "E_WHEELS_MISSING", "Offline wheels missing", "Restore bundled wheels or explicitly use --with-deps")
    else:
        # A checkpoint belongs to an install attempt, not to site-packages.
        # The venv may have been deleted/replaced or the lockfile changed.
        # pip is idempotent and cheaply checks the current environment offline.
        _say("[4/%d] %s ..." % (len(STEPS), STEP_LABELS["deps"]))
        argv = [str(vpy), "-m", "pip", "install", "--no-index",
                "--find-links", str(wheels), "-r", str(root / "requirements.lock")]
        if with_deps:
            argv = [str(vpy), "-m", "pip", "install", "-r", str(root / "requirements.lock")]
            _say("      --with-deps：允许访问包索引（会联网）")
        last = {"pct": -1}

        def on_line(line: str) -> None:
            label = proc.pip_progress(line)
            if label:
                _say("      · %s" % label)
            elif line.strip().lower().startswith("error"):
                _say("      · %s" % line.strip()[:160])

        res = proc.run_bounded(argv, cwd=root, timeout=max(600.0, timeout_base * 2),
                               env={"PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"},
                               label="deps", log_dir=log_dir, on_line=on_line)
        if not res["ok"]:
            code, message, fix = _explain_step("deps", res)
            record("deps", "FAIL", code=code, detail=message, log=res.get("log"),
                   tail=res.get("tail", "")[-500:], kill=res.get("kill"), timed_out=res.get("timed_out"))
            _say("      FAIL %s  (%.1fs)" % (code, res["duration_ms"] / 1000.0))
            _say("      %s" % message)
            _say("      处理: %s" % fix)
            return _finish(root, steps, False, code, message, fix)
        _say("      OK (%.1fs)" % (res["duration_ms"] / 1000.0))
        record("deps", "OK", duration_ms=res["duration_ms"], log=res.get("log"))

    # 5) doctor
    if doctor:
        _say("[5/%d] %s ..." % (len(STEPS), STEP_LABELS["doctor"]))
        res = proc.run_bounded([str(vpy), "-B", "-X", "utf8", "-c",
                                "import sys;from agenthub_onboarding.cli import _doctor_doc;"
                                "d=_doctor_doc(sys.argv[1]);print('doctor status:',d.get('status'));"
                                "raise SystemExit(0 if d.get('status') == 'PASS' else (4 if d.get('status') == 'WARN' else 3)",
                                str(root)], cwd=root,
                               timeout=240.0, env={"PYTHONPATH": "%s;%s" % (root, root / "src")},
                               label="doctor", log_dir=log_dir)
        state = "OK" if res["ok"] else "WARN"
        record("doctor", state, duration_ms=res["duration_ms"], log=res.get("log"),
               code="OK" if res["ok"] else "W_DOCTOR_NONZERO")
        _say("      %s (%.1fs)%s" % (state, res["duration_ms"] / 1000.0,
                                   "" if res["ok"] else "  → doctor.cmd --explain 查看原因"))
    return _finish(root, steps, True, "OK", "安装完成", "")


def _explain_step(step: str, res: dict) -> tuple[str, str, str]:
    tail = (res.get("tail") or "").strip()
    low = tail.lower()
    if res.get("timed_out"):
        seconds = int(round(float(res.get("timeout_s") or 0)))
        span = ("%d 秒" % seconds) if seconds < 120 else ("%d 分钟" % int(round(seconds / 60.0)))
        code = "E_%s_TIMEOUT" % step.upper()
        message = ("%s超过 %s 未完成，已只终止本安装器启动的子进程树（%s）。" %
                   (STEP_LABELS.get(step), span, res.get("kill")))
        fix = ("检查杀毒/索引器是否锁定 .venv 或 wheels；关闭占用该目录的进程后 "
               "运行 install.cmd --resume（已完成步骤不会重跑）。")
        if step == "deps":
            message += " pip 为离线模式，不涉及网络下载。"
            fix = ("离线 wheels 已随包；若被杀毒扫描阻塞，加入排除项后 --resume。"
                   "也可 install.cmd --with-deps 显式联网（需自担网络风险）。")
        return code, message, fix
    if step == "venv":
        if "Permission" in tail or "WinError 5" in tail:
            return ("E_VENV_PERMISSION", "创建 .venv 被系统拒绝：%s" % tail[-160:],
                    "不要把发行包解压到受保护目录（Program Files/系统盘根）；换到用户可写目录。")
        if "No module named venv" in tail or "ensurepip" in low:
            return ("E_VENV_BROKEN", "该 Python 安装缺少 venv/ensurepip 组件：%s" % tail[-160:],
                    "用 python.org 安装包修复/重装 CPython 3.12（勾选 pip 与 venv）。")
        return ("E_VENV_FAILED", "创建 venv 失败（rc=%s）：%s" % (res.get("rc"), tail[-200:]),
                "确认解释器可执行；路径含空格/中文时仍应可用，若失败请运行 diagnose.cmd --copy。")
    if step == "provenance":
        return ("E_PROVENANCE", "记录 venv 来源失败：%s" % tail[-200:],
                "确认 scripts/install_bootstrap.py 存在；重新解压发行包后 --resume。")
    if step == "deps":
        if "No matching distribution" in tail or "Could not find a version" in tail:
            return ("E_DEPS_WHEEL_INCOMPATIBLE",
                    "离线 wheels 缺包或与当前解释器不匹配（wheels 只覆盖 CPython 3.12）：%s" % tail[-200:],
                    "确认 wheels\\ 下三个 .whl 都在，并用官方 CPython 3.12.x 重新安装；本包不宣称 3.13 兼容。")
        if "Permission" in tail or "WinError 5" in tail:
            return ("E_DEPS_PERMISSION", "写入 site-packages 被拒绝：%s" % tail[-160:],
                    "关闭占用 .venv 的程序，确认目录可写后 --resume。")
        return ("E_DEPS_FAILED", "依赖安装失败（rc=%s）：%s" % (res.get("rc"), tail[-220:]),
                "重跑 install.cmd --resume；仍失败时提供了脱敏诊断：diagnose.cmd --copy")
    return ("E_%s" % step.upper(), (tail[-200:] or "未知失败"), "运行 diagnose.cmd --copy 并附上日志。")


def _finish(root: Path, steps: list, ok: bool, code: str, message: str, fix: str) -> dict:
    ckpt = load_checkpoint(root)
    ckpt.update({"ok": ok, "code": code, "message": message, "fix": fix,
                 "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    _save(root, ckpt)
    if ok:
        _say("")
        _say("[DONE] %s" % message)
        _say("[NEXT] wizard.cmd   （显示数据根/端口后再写入配置）")
        _say("[NEXT] start.cmd    （启动后显示版本/实例/诊断入口）")
    else:
        _say("")
        _say("[STOP] %s" % code)
        _say("[HINT] 修复后：install.cmd --resume（断点续装，不重复已完成步骤）")
        _say("[HINT] 需要支持时：diagnose.cmd --copy（脱敏、可复制）")
    return {"ok": ok, "code": code, "message": message, "fix": fix, "steps": steps,
            "checkpoint": str(_checkpoint_path(root))}
