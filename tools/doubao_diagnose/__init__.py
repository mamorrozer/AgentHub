# -*- coding: utf-8 -*-
"""D02 · 豆包客户端故障诊断与能力降级（只读、可离线）。

输入是已经产生的 stdout/stderr/退出码/超时事实；本模块不启动任何模型请求。
输出是结构化的故障类别、能力标签、重试策略与最短人工处理步骤。
"""

from .classify import diagnose
from .ledger import FaultLedger

__all__ = ["diagnose", "FaultLedger"]
