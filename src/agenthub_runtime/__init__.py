# -*- coding: utf-8 -*-
"""AgentHub runtime identity package (N01).

单一版本事实源的最小实现：任何 AI / Panel / MCP / Worker 在进程内先问
``agenthub_runtime.identity()``，即可知道自己正在使用的产品版本、构建号、
源码摘要、程序根与数据根，而不必推断目录名或靠 PYTHONPATH 猜。

公开接口（保持稳定、无网络、无凭据、无进程拉起）::

    identity(component=None)     -> dict   当前进程版本事实
    hello(component)             -> dict   握手结果（OK / WARN / REFUSE）
    require(component)           -> dict   REFUSE 时抛出 RuntimeRefusal
    source_digest()              -> dict   源码树摘要
    doctor()                     -> dict   运行时体检

本模块只读文件，不写任何状态；写入行为只在显式的 CLI 子命令中出现。
"""

from .version import (  # noqa: F401
    APP_ROOT,
    MANIFEST_NAME,
    is_inside,
    load_manifest,
    product_identity,
    read_constant,
    resolve_module,
    source_digest,
)
from .handshake import (  # noqa: F401
    RuntimeRefusal,
    hello,
    identity,
    require,
    verify_peer,
)

__version__ = "0.1.0-n01"

__all__ = [
    "APP_ROOT",
    "MANIFEST_NAME",
    "RuntimeRefusal",
    "__version__",
    "hello",
    "identity",
    "is_inside",
    "load_manifest",
    "product_identity",
    "read_constant",
    "require",
    "resolve_module",
    "source_digest",
    "verify_peer",
]
