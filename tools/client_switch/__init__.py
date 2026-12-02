# -*- coding: utf-8 -*-
"""D03 · 客户端订阅切换与项目级选择策略。

Pure evaluation over a project config fixture: no client is launched, no
quota is consumed, and a blocked subscription is never retried automatically.
"""

from .config import load_config, validate_config
from .policy import select

__all__ = ["load_config", "validate_config", "select"]
