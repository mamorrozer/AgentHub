"""S08 独立桌面工作台。

复用 L02 的 Gateway / task / capability / 授权 / 停止链；本包只做：
状态聚合、能力自动检测、布局计算、低资源限流、文件交换进度、独立 UI。

不新建 Workspace Manager，不新建桌面输入通道，不绕过人工授权。
"""
from __future__ import annotations

from .paths import ensure_import_paths

# 让 l02_bridge / agenthub_ws / agenthub_cu 可用；不改变它们的行为。
ensure_import_paths()

__all__ = ["ensure_import_paths"]
__version__ = "0.1.0-s08"
