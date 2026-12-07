#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AgentHub V1.4 一键演示（离线）：一句话建项目 → 计划 → 改计划 → 首页七要素。

不调用任何模型，不消耗额度：只演示对话式入口、计划草稿、模式额度、记忆与
首页的数据来源。真实执行请用面板或 ``scripts/v14_real_run.py``。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEMO_NAME = "V14演示项目"
DEMO_PROJECT_KEY = "v14-demo"


def _ensure_demo_policy(project: Path) -> dict:
    """Register the demo project's explicit, local-only authorization.

    The demo plan names online clients (implement/review are routed to
    antigravity/doubao) but never executes them.  C2 had no project block at
    all, so ``build_steps`` refused the whole plan with PROJECT_NOT_AUTHORIZED.
    The honest fix is an explicit project-level policy: local is enabled, and
    the online clients are declared *plan-only* - planning may record them,
    execution is always refused (see ``personal.authorization.decide``).
    This is a project-scoped declaration, not a relaxation of production
    permissions: no client is enabled for a send.
    """
    path = project / ".agenthub_personal" / "worker_policy.json"
    if path.is_file():
        return {"status": "kept", "path": str(path)}
    policy = {
        "schema": "agenthub.external-workers.config/1",
        "updated_at": "2026-12-04",
        "default_project": DEMO_PROJECT_KEY,
        "defaults": {
            "local": {"enabled": True, "enabled_by": "V14 offline demo"},
            "codex": {"enabled": False},
        },
        "projects": {
            DEMO_PROJECT_KEY: {
                "project_id": str(Path(project).resolve()),
                "preferred_clients": ["local"],
                "automatic_fallback": False,
                "local": {"enabled": True, "enabled_by": "built-in deterministic adapter"},
                "plan_only_clients": ["antigravity", "doubao"],
                "antigravity": {"enabled": False,
                                "enabled_by": "plan-only in the offline demo; never sent"},
                "doubao": {"enabled": False,
                           "enabled_by": "plan-only in the offline demo; never sent"},
                "codex": {"enabled": False},
                "computer_use": {"prefer_local_api": True, "allow_clients": [],
                                 "exclusive_desktop": True},
            }
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": "created", "path": str(path)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-panel", action="store_true", help="演示后启动 127.0.0.1:8765 面板")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--keep", action="store_true", help="保留演示项目（默认每次重建）")
    args = parser.parse_args()

    from personal.v14 import conversation, dashboard, memory, modes, planner, projects

    demo_dir = ROOT / "projects" / DEMO_NAME
    if demo_dir.exists() and not args.keep:
        shutil.rmtree(demo_dir)

    print("=" * 70)
    print("AgentHub V1.4 Personal · 自然语言工作台演示（离线，不调用模型）")
    print("=" * 70)

    print("\n[1] 三种执行模式（预算 / 并行 / 修复 / 超时）")
    for item in modes.describe()["modes"]:
        print("  %-9s 预算=%-2s 并行=%s 修复=%s 超时=%ss 默认=%s" % (
            item["label"], item["budget"], item["max_parallel"],
            item["max_repair_rounds"], item["timeout_seconds"], item.get("is_default")))

    goal = ("做一个纯本地命令行读书笔记统计工具：读取 notes.jsonl（每行一条 JSON，"
            "字段 date=YYYY-MM-DD、book=书名、words=字数），按书统计总字数与条目数，"
            "输出 results/books.json。约束：只用 Python 标准库，不联网；"
            "测试覆盖空文件与多本书")
    print("\n[2] 一句话建项目（对话式入口，只生成草稿，不执行）")
    chat = conversation.chat(text=goal, mode="balanced", display_name=DEMO_NAME)
    # chat() returns a relative id; every later step needs the absolute path so the
    # demo also works when CWD is not the release root.
    project = chat.get("abs_project") or chat["project"]
    print("  项目:", chat["project"])
    print("  草稿:", chat.get("draft_id"), "· 会话:", chat.get("session_id"))
    print((chat.get("reply") or "").strip())
    auth = _ensure_demo_policy(Path(project))
    if auth["status"] == "created":
        print("  授权: 已写入项目级 worker_policy.json（local 启用；antigravity/doubao 仅计划态，不发送）")
    else:
        print("  授权: 保留已有的项目级 worker_policy.json（未覆盖）")

    print("\n[3] 改计划：改成深度模式 + 测试改用 Antigravity")
    rev = conversation.revise(project, "改成深度模式", session_id=chat["session_id"])
    print("  模式:", rev.get("mode"), "· 步骤:", rev.get("step_count"), "·", rev.get("changes"))
    rev2 = conversation.revise(project, "测试改用 Antigravity", session_id=chat["session_id"])
    print("  变更:", rev2.get("changes"))

    print("\n[4] 应用计划（写入唯一状态源 state.json，不执行）")
    applied = conversation.apply(project, session_id=chat["session_id"], mode="deep")
    print("  步骤数:", applied.get("steps"), "· review_required:", applied.get("review_required"))

    print("\n[5] 首页七要素")
    home = dashboard.home(project)
    print("  目标:", (home.get("goal") or "")[:70])
    print("  模式:", home["mode"]["label"], "· 进度:", home["progress"]["percent"], "%")
    print("  步骤统计:", home["counts"])
    print("  分工:", [(d["step_id"], d["agent"], d.get("model")) for d in home["division"]])
    print("  产物:", home["artifacts"]["verified"], "/", home["artifacts"]["count"])
    print("  待处理错误:", home["errors"])
    print("  下一步:", [a["kind"] for a in home["next"]])
    print("  额度:", home["quota"]["quota"], "(无来源时不编造)")

    print("\n[6] 项目记忆")
    memory.remember(project, "decision", "演示模式：深度 + Antigravity 测试", source="demo")
    for rec in memory.recall(project, limit=5)["records"]:
        print("  [%s] %s" % (rec.get("kind"), rec.get("text")))

    print("\n[7] TASK40/41/42 适配状态")
    print("  planner:", planner.upstream_probe().get("status"))
    print("  memory:", memory.upstream_probe().get("status"))

    print("\n[8] 已有的真实项目（来自同一份 state.json）")
    for rel in ("projects/V14日记统计", "projects/imp__ext_sample"):
        p = ROOT / rel
        if not (p / ".agenthub_personal" / "state.json").is_file():
            continue
        try:
            h = dashboard.home(rel)
        except Exception as exc:
            print("  %s → 读取失败 %s" % (rel, exc))
            continue
        print("  %-28s 状态=%s 进度=%s%% 产物=%s/%s 下一步=%s" % (
            rel, h["mode"]["label"], h["progress"]["percent"],
            h["artifacts"]["verified"], h["artifacts"]["count"],
            [a["kind"] for a in h["next"]]))

    if args.start_panel:
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8",
                               str(ROOT / "scripts" / "panel_ctl.py"), "start"],
                              capture_output=True, text=True, timeout=40)
        print("\n" + (proc.stdout or "").strip())
        if not args.no_browser:
            webbrowser.open("http://127.0.0.1:8765")
    else:
        print("\n启动面板: start.cmd    地址: http://127.0.0.1:8765")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
