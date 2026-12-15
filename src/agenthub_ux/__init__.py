# -*- coding: utf-8 -*-
"""AgentHub P03 usability layer.

这一个包只做“日常使用”需要的事，不复制核心能力：

* 生命周期：启动 / 停止 / 重启 / 打开（复用 ``scripts/l05_ctl.py``）；
* 事实展示：版本、构建号、程序根、数据根、端口（读 ``VERSION.json`` /
  ``agenthub_runtime``，不按目录名推断）；
* 体检：把已有 doctor、端口、数据目录、客户端、成本模式、远程草稿、
  工作流、VM 就绪度集中成一张可执行的清单；
* 引导：项目创建/导入、AI 客户端接入、四个工作流入口、失败修复建议；
* 交付报告：任务状态、失败原因、产物、下一步。

约束：
* 不提供预算授予、远程任务批准、独立审批绕过的任何入口；
* 不修改用户项目数据；所有写入限于 ``data/ux``、``scripts/state`` 与
  ``config/cost_mode.json`` 的显式开关；
* 缺哪个组件就诚实显示 ``not_integrated``，不伪造版本或状态。
"""

__version__ = "0.3.0-dev"

SCHEMA_PREFIX = "agenthub.ux"

__all__ = ["__version__", "SCHEMA_PREFIX"]
