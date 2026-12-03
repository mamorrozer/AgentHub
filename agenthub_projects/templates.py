# -*- coding: utf-8 -*-
"""Project-level task templates, test commands and cost policy.

These are *recommendations* attached to a project profile.  They do not create
a scheduler, a quota ledger or a second cost table: execution still goes
through ``personal.core`` / Controller and online calls still go through
``personal.authorization``.
"""
from __future__ import annotations

WORKFLOW_CATALOG = [
    {"id": "01_embedded_software_testing", "label": "嵌入式软件测试",
     "stacks": ["embedded"]},
    {"id": "02_python_general_dev", "label": "Python 与通用软件开发",
     "stacks": ["python", "cpp"]},
    {"id": "03_bug_repro_regression", "label": "缺陷复现与回归",
     "stacks": ["python", "cpp", "docs"]},
    {"id": "04_code_review_repair", "label": "代码审查与修复",
     "stacks": ["python", "cpp", "embedded"]},
    {"id": "05_embedded_ai_projects", "label": "嵌入式 AI 项目",
     "stacks": ["embedded"]},
]


def _task(task_id: str, title: str, role: str, detail: str,
          artifacts: list[str], command: str = "") -> dict:
    return {"id": task_id, "title": title, "role": role, "detail": detail,
            "expected_artifacts": artifacts, "command": command,
            "executed_by_import": False}


def _stack_tasks(primary: str, tests: list[dict], build: list[dict]) -> list[dict]:
    first_test = tests[0]["command"] if tests and tests[0].get("command") else ""
    if primary == "python":
        return [
            _task("inventory", "只读事实清点", "requirements",
                  "读取项目摘要、目录结构、README 与构建/测试证据，不运行项目代码。",
                  ["inputs/project_summary.json"]),
            _task("baseline-test", "基线测试（显式执行）", "verify",
                  "在 Controller 中显式执行检测到的测试命令；导入过程不会执行。",
                  ["results/baseline_test.json"], first_test),
            _task("implement", "按任务实现变更", "implement",
                  "只在授权范围内修改；默认在独占工作区或由 Controller 管理的产物目录。",
                  ["src/"]),
            _task("verify", "回归与证据", "verify",
                  "复跑测试并记录退出码、日志与哈希，不伪造 PASS。",
                  ["results/test_results.json"], first_test),
        ]
    if primary == "cpp":
        return [
            _task("configure", "配置构建", "verify",
                  "使用检测到的 CMake/Make 配置命令；导入过程不会自动执行。",
                  ["results/configure.log"], "cmake -S . -B build"),
            _task("build", "构建与告警清点", "implement",
                  "只在构建输出目录写入；源文件改动需要显式写授权。",
                  ["results/build.log"], "cmake --build build"),
            _task("ctest", "运行 CTest", "verify",
                  "执行 CMake 注册的测试并保存退出码与日志。",
                  ["results/ctest.log"], "ctest --test-dir build --output-on-failure"),
            _task("review", "C/C++ 审查", "review",
                  "审查未定义行为、边界、资源释放与测试覆盖。",
                  ["results/review.md"]),
        ]
    if primary == "embedded":
        return [
            _task("toolchain", "工具链与目标板清点", "requirements",
                  "识别 PlatformIO/Keil/IAR/Zephyr/ESP-IDF/STM32 证据；不连接真实硬件。",
                  ["inputs/toolchain.json"]),
            _task("build", "固件构建", "implement",
                  "使用项目既有构建命令；产物写入构建目录。",
                  ["results/firmware_build.log"], (build[0]["commands"][0]["command"]
                                                   if build and build[0].get("commands") else "")),
            _task("native-test", "本机单元测试", "verify",
                  "优先运行可离线执行的 native 测试；不操作真实设备。",
                  ["results/native_test.log"], "pio test -e native"),
            _task("target-verify", "目标板验证（需人工/真实设备）", "verify",
                  "本工作台不自动执行；仅登记需要人工确认的项。",
                  ["results/target_verify.md"]),
        ]
    return [
        _task("outline", "文档大纲与读者确认", "requirements",
              "从 README 与目录结构生成大纲，不修改原文。",
              ["inputs/outline.md"]),
        _task("link-check", "链接与结构检查", "verify",
              "只读检查相对链接与目录引用；需要构建工具时显式执行。",
              ["results/link_check.json"],
              (build[0]["commands"][0]["command"] if build and build[0].get("commands") else "")),
        _task("preview", "预览与交付", "review",
              "生成只读预览与变更清单，等待人工确认。",
              ["results/preview.md"]),
    ]


def build(scan: dict) -> dict:
    primary = (scan.get("stack") or {}).get("primary") or "unknown"
    tests = scan.get("tests") or []
    build_systems = scan.get("build") or []
    tasks = _stack_tasks(primary, tests, build_systems)
    workflows = [item for item in WORKFLOW_CATALOG
                 if primary in item["stacks"] or primary == "unknown"]
    if not workflows:
        workflows = WORKFLOW_CATALOG
    command_rows = []
    for item in build_systems:
        for command in item.get("commands") or []:
            command_rows.append({
                "id": "%s-%s" % (item["id"], command.get("purpose")),
                "command": command.get("command"),
                "purpose": command.get("purpose"),
                "kind": "build",
                "source": item["label"],
                "executed": False,
            })
    for item in tests:
        if item.get("command"):
            command_rows.append({
                "id": item["id"], "command": item["command"],
                "purpose": "test", "kind": "test",
                "source": item["label"], "executed": False,
                "note": item.get("note", ""),
            })
    primary_test = next((row["command"] for row in command_rows
                         if row["kind"] == "test"), "")
    return {
        "primary_stack": primary,
        "tasks": tasks,
        "workflow_templates": workflows,
        "suggested_workflow": workflows[0]["id"] if workflows else None,
        "commands": command_rows[:16],
        "primary_test_command": primary_test,
        "test_command_source": "detected; not executed during import",
        "cost_policy": {
            "mode": "low_cost",
            "prefer_local": True,
            "max_parallel": 2 if primary in ("cpp", "python") else 1,
            "launch_budget": 8,
            "online_workers": "不改变 personal.authorization / 项目 worker_policy 的既有决定",
            "no_new_ledger": True,
            "note": ("项目级策略只做建议与上限标签；配额、预算、路由仍由既有 "
                     "personal.quota / personal.authorization / agenthub_cost 决定。"),
        },
        "execution": {
            "import_executes": False,
            "commands_executed": [],
            "note": "所有命令均为建议；必须由用户或既有 Controller 显式执行。",
        },
    }
