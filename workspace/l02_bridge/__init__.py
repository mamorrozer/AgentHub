"""L02 · AgentHub Workspace × Computer Use 联调桥（独立工作区）。

本包只新增文件，不修改 K04 / K05 任何源码：
- K04 提供真实 Guest Agent 服务（HTTP + HMAC + nonce + capability scope）；
- K05 提供 12 个 CU 工具契约、策略、任务锁、失联保护与审计；
- L02 提供 Guest 侧扩展（合成显示 + K04 未覆盖的 6 个工具）、host 侧
  `K04GuestBackend`、统一任务编排网关、副屏工作台与验收脚本。
"""
from .paths import ensure_paths

ensure_paths()

__version__ = "0.1.0-l02"
