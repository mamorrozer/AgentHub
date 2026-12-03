# -*- coding: utf-8 -*-
"""The single document the start page renders.

One call answers: which version am I running, where is my data, is the console
up, which projects exist, are clients connected, is anything waiting for a local
approval, which workflow do I pick, what is failing, how do I fix it, and what
does an update keep.
"""
from __future__ import annotations

from . import __version__ as _UX_VERSION
from . import clients, cost, identity, lifecycle, projects, remote, report, update, vm, workflows

SCHEMA = "agenthub.ux.overview/1"


def _task(project: str | None) -> dict | None:
    if not project:
        return None
    try:
        return report.build(project)
    except FileNotFoundError:
        return {"error": "项目未初始化", "project": project}
    except Exception as exc:  # noqa: BLE001 - a broken project must not break the page
        return {"error": "%s: %s" % (type(exc).__name__, exc), "project": project}


def overview(project: str | None = None) -> dict:
    ident = identity.identity()
    run = lifecycle.status()
    remote_doc = remote.summary()
    cost_doc = cost.summary()
    flow_doc = workflows.summary()
    proj_doc = projects.summary(project)
    client_doc = clients.summary()
    vm_doc = vm.summary()
    update_doc = update.state()
    task_doc = _task(project)

    banners = []
    if remote_doc.get("pending"):
        banners.append({
            "level": "warn",
            "title": "%d 条远程草稿等待本机审批" % remote_doc["pending"],
            "detail": ("审批只在本机命令行完成：%s"
                       "（面板没有批准按钮，也不会代你授予预算）" % remote_doc["approve_command"]),
        })
    if not run["running"]:
        banners.append({"level": "info", "title": "控制台当前未运行",
                        "detail": "在命令行运行 agenthub.cmd start 可重新启动。"})
    if not vm_doc["ready"]:
        banners.append({"level": "info", "title": "真实 VMware 未就绪",
                        "detail": vm_doc["detail"] + "；" + vm_doc["fallback"]})
    if task_doc and task_doc.get("counts", {}).get("failed"):
        banners.append({"level": "warn", "title": "%d 个步骤失败" % task_doc["counts"]["failed"],
                        "detail": "见下方“任务”卡片；每条失败都给了可执行的修复，不会自动重跑。"})
    if update_doc.get("missing"):
        banners.append({"level": "info", "title": "部分受保护目录尚未创建：%s"
                        % ", ".join(update_doc["missing"]),
                        "detail": "首次启动后会自动出现；升级前不要删除 data/ 或 config/。"})

    return {
        "schema": SCHEMA,
        "generated_at": identity.now(),
        "ux_version": _UX_VERSION,
        "identity": ident,
        "runtime": run,
        "projects": proj_doc,
        "clients": client_doc,
        "remote": remote_doc,
        "workflows": flow_doc,
        "cost": cost_doc,
        "workspace": {"vm": vm_doc, "browser": vm_doc["browser"]},
        "task": task_doc,
        "update": update_doc,
        "banners": banners,
        "start_here": first_steps(run, proj_doc, client_doc, remote_doc),
    }


def first_steps(run: dict, proj_doc: dict, client_doc: dict, remote_doc: dict) -> list[dict]:
    steps = []
    steps.append({
        "id": "run", "done": bool(run.get("running")),
        "title": "控制台在运行",
        "detail": run.get("url") if run.get("running") else "运行 agenthub.cmd start",
    })
    steps.append({
        "id": "project", "done": bool(proj_doc.get("count")),
        "title": "有一个项目",
        "detail": ("已有 %d 个" % proj_doc.get("count")) if proj_doc.get("count")
                  else "用“新建项目”写下目标，或导入已有目录",
    })
    verified = (client_doc.get("execution_verified") or 0) > 0
    steps.append({
        "id": "client", "done": verified,
        "title": "至少一个客户端做过真实执行验证",
        "detail": ("已验证 %d 个" % client_doc.get("execution_verified"))
                  if verified else "未验证也可以先用本地模式；在线客户端需要本机批准一次真实校验",
    })
    steps.append({
        "id": "approval", "done": not remote_doc.get("pending"),
        "title": "没有待审批的远程草稿",
        "detail": ("待审批 %d 条，去命令行处理" % remote_doc.get("pending"))
                  if remote_doc.get("pending") else "干净",
    })
    return steps
