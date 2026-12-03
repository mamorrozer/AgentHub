"""K05 统一错误码。

所有错误都携带稳定 code，便于 MCP 调用方与离线测试断言；
detail 只用于本地审计，不回传敏感屏幕内容。
"""
from __future__ import annotations


class CuError(RuntimeError):
    def __init__(self, code: str, detail: str = "", **extra):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = str(code)
        self.detail = str(detail)
        self.extra = dict(extra)

    def to_dict(self) -> dict:
        payload = {"code": self.code, "detail": self.detail}
        if self.extra:
            payload["extra"] = self.extra
        return payload


class PolicyDenied(CuError):
    """策略拒绝：白名单、工作空间、前台输入、真实支付页面等。"""


class TargetError(CuError):
    """目标窗口不可解析 / 身份校验失败。"""


class BackendUnavailable(CuError):
    """后端未实现、未连接或能力未核实。"""


class TimeoutExceeded(CuError):
    """操作超时。动作可能已部分生效，审计记 timeout 而非 ok。"""


class Stopped(CuError):
    """紧急停止或任务失联。"""


class RateLimited(CuError):
    """超过操作速率限制。"""


class LockContended(CuError):
    """任务锁被同一任务的其他会话持有。"""
