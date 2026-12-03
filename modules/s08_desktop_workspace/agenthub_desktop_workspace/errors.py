"""错误目录与分类。

面向用户的中文提示只描述「发生了什么 / 下一步怎么做」，不包含
secret、cap_id、确认码或任何凭证。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SEVERITY_INFO = "info"
SEVERITY_WARN = "warn"
SEVERITY_ERROR = "error"
SEVERITY_CRITICAL = "critical"

REQUIRED_CODES = (
    "GUEST_AGENT_NOT_INSTALLED",
    "CERT_MISMATCH",
    "NETWORK_DOWN",
    "VM_NOT_STARTED",
)

_CATALOG: dict[str, dict[str, Any]] = {
    "VM_NOT_EXIST": {
        "title": "未检测到客体虚拟机",
        "detail": "M02 计划的 vmx / vmdk 不存在；当前只能使用模拟客体或独立浏览器入口。",
        "hint": "先按 M02 Runbook 部署客体；在此之前工作台会明确标记 SIMULATED_GUEST。",
        "severity": SEVERITY_WARN,
        "actions": ["使用模拟客体", "打开独立浏览器入口", "查看部署预览"],
    },
    "VM_NOT_STARTED": {
        "title": "虚拟机未启动",
        "detail": "vmx 已存在，但 VMware 报告的运行列表里没有这台客体。",
        "hint": "启动客体后等待 Guest Agent 自动登录；工作台不会代为启动 VM。",
        "severity": SEVERITY_ERROR,
        "actions": ["查看部署预览", "改用模拟客体"],
    },
    "GUEST_AGENT_NOT_INSTALLED": {
        "title": "Guest Agent 未安装或未运行",
        "detail": "host-only 网络可达，但 8770 端口没有 Agent 应答。",
        "hint": "在客体内运行 install_guest_agent.ps1，并确认计划任务处于 At Logon 的交互式会话。",
        "severity": SEVERITY_ERROR,
        "actions": ["查看安装步骤", "改用模拟客体"],
    },
    "CERT_MISMATCH": {
        "title": "证书 / SPKI pin 不匹配",
        "detail": "TLS 握手成功，但对端 SPKI 与本地 pin 不一致；或本地证书与 pin 文件已经漂移。",
        "hint": "重新执行 M02 prepare 生成证书与 pin，并同步客体内的同一份证书；不要绕过 pin。",
        "severity": SEVERITY_CRITICAL,
        "actions": ["重新生成证书", "查看安全边界"],
    },
    "NETWORK_DOWN": {
        "title": "host-only 网络未就绪",
        "detail": "宿主上没有 192.168.36.1 的 VMnet1 地址，或到客体的 TCP 连接超时。",
        "hint": "确认 VMnet1 为 host-only 且宿主地址为 192.168.36.1/24；本工作台不会修改 VMnet。",
        "severity": SEVERITY_ERROR,
        "actions": ["检查网络配置", "改用模拟客体"],
    },
    "PORT_IN_USE": {
        "title": "端口被占用",
        "detail": "目标端口已被其他进程或另一个工作台实例监听。",
        "hint": "关闭重复实例，或在配置里改用其他合成端口。",
        "severity": SEVERITY_ERROR,
        "actions": ["查看端口占用", "重试"],
    },
    "NOT_CONNECTED": {
        "title": "尚未连接客体",
        "detail": "会话没有建立，读屏与输入都不可用。",
        "hint": "先点「申请授权」，在启动终端读取 6 位确认码，再提交连接。",
        "severity": SEVERITY_WARN,
        "actions": ["申请授权", "连接"],
    },
    "APPROVAL_REQUIRED": {
        "title": "需要人工授权",
        "detail": "该动作要求在操作者终端完成一次性确认。",
        "hint": "确认码只出现在启动工作台的终端；不要把确认码输入到网页以外的位置。",
        "severity": SEVERITY_WARN,
        "actions": ["申请授权", "输入确认码"],
    },
    "CAPABILITY_EXPIRED": {
        "title": "授权已过期",
        "detail": "capability 的 TTL 已到，客体侧拒绝继续执行。",
        "hint": "重新走一次人工授权并建立新会话；旧 capability 不会自动续期。",
        "severity": SEVERITY_ERROR,
        "actions": ["重新连接", "查看授权有效期"],
    },
    "AUTH_EXPIRED": {
        "title": "授权已过期",
        "detail": "当前展示的会话授权已经超过有效期。",
        "hint": "断开后重新申请授权；工作台不会静默续期。",
        "severity": SEVERITY_ERROR,
        "actions": ["重新连接"],
    },
    "PAUSED": {
        "title": "会话已暂停",
        "detail": "暂停期间只允许只读操作，输入类工具被拒绝。",
        "hint": "确认画面后点「恢复」。",
        "severity": SEVERITY_WARN,
        "actions": ["恢复"],
    },
    "STOPPED": {
        "title": "已紧急停止",
        "detail": "三层停止已置位：宿主闸门、会话 stop flag、客体 stop_execution。",
        "hint": "排除原因后点「恢复」；恢复需要操作者确认。",
        "severity": SEVERITY_CRITICAL,
        "actions": ["恢复", "断开"],
    },
    "GUEST_UNAVAILABLE": {
        "title": "客体暂时不可达",
        "detail": "签名请求没有得到客体响应，可能是 Guest 退出或网络抖动。",
        "hint": "等待连接质量恢复；持续失败请断开后重连。",
        "severity": SEVERITY_ERROR,
        "actions": ["重试", "断开"],
    },
    "RESOURCE_LIMIT": {
        "title": "触发低资源限制",
        "detail": "截图频率、缓存或并发任务已达到配置上限。",
        "hint": "等待一个刷新周期，或关闭低资源模式（会提高宿主占用）。",
        "severity": SEVERITY_WARN,
        "actions": ["降低频率", "关闭低资源模式"],
    },
    "FILE_TOO_LARGE": {
        "title": "文件超过交换上限",
        "detail": "单文件上限 8 MB，走 L02 沙箱文件通道。",
        "hint": "先拆分文件，或改用客体侧脚本处理大文件。",
        "severity": SEVERITY_WARN,
        "actions": ["拆分文件"],
    },
    "FILE_HASH_MISMATCH": {
        "title": "产物哈希不一致",
        "detail": "下载内容的 sha256 与客体声明不一致，已拒绝落盘。",
        "hint": "重新取回并核对哈希；不要使用未校验的产物。",
        "severity": SEVERITY_ERROR,
        "actions": ["重新取回"],
    },
    "FILE_NOT_FOUND": {
        "title": "客体侧文件不存在",
        "detail": "请求的文件不在客体 sandbox 内。",
        "hint": "确认文件名与目录；客体只允许 sandbox 内相对路径。",
        "severity": SEVERITY_WARN,
        "actions": ["刷新文件列表"],
    },
    "MODE_NO_AGENT": {
        "title": "当前模式没有 Guest Agent",
        "detail": "独立浏览器入口不承载真实桌面，也不接受键鼠注入。",
        "hint": "需要桌面能力时切换到模拟客体或真实客体模式。",
        "severity": SEVERITY_INFO,
        "actions": ["切换模式"],
    },
    "UNKNOWN": {
        "title": "未分类错误",
        "detail": "请查看事件日志中的原始 code。",
        "hint": "保留日志并重试；不要绕过授权链。",
        "severity": SEVERITY_ERROR,
        "actions": ["查看日志"],
    },
}

# L02 / K05 / TLS / socket 错误码到本工作台错误码的映射
ALIASES = {
    "E_CERT_PIN_MISMATCH": "CERT_MISMATCH",
    "E_TLS": "CERT_MISMATCH",
    "TLS_PIN_MISSING": "CERT_MISMATCH",
    "E_AUTH_MISSING": "CAPABILITY_EXPIRED",
    "E_CAP_EXPIRED": "CAPABILITY_EXPIRED",
    "E_CAP_UNKNOWN": "CAPABILITY_EXPIRED",
    "E_SECRET_MISSING": "GUEST_AGENT_NOT_INSTALLED",
    "E_SECRET_PERMS": "GUEST_AGENT_NOT_INSTALLED",
    "VM_NOT_RUNNING": "VM_NOT_STARTED",
    "AGENT_NOT_READY": "GUEST_AGENT_NOT_INSTALLED",
    "AGENT_EXITED": "GUEST_AGENT_NOT_INSTALLED",
    "TASK_ID_MISMATCH": "GUEST_AGENT_NOT_INSTALLED",
    "GUEST_UNAVAILABLE": "GUEST_UNAVAILABLE",
    "NO_CAPABILITY": "NOT_CONNECTED",
    "NOT_CONNECTED": "NOT_CONNECTED",
    "TIMEOUT": "NETWORK_DOWN",
    "CONNECTION_REFUSED": "NETWORK_DOWN",
    "RATE_LIMITED": "RESOURCE_LIMIT",
    "BUSY": "RESOURCE_LIMIT",
    "LOCK_CONTENDED": "RESOURCE_LIMIT",
}


@dataclass(frozen=True)
class Issue:
    code: str
    title: str
    detail: str
    hint: str
    severity: str
    actions: tuple[str, ...] = ()
    source: str = ""
    raw_code: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "title": self.title,
            "detail": self.detail,
            "hint": self.hint,
            "severity": self.severity,
            "actions": list(self.actions),
            "source": self.source,
            "raw_code": self.raw_code,
        }


class IssueError(RuntimeError):
    """工作台内部错误：带稳定 code，交给 UI 渲染成中文提示。"""

    def __init__(self, code: str, detail: str = "", **extra):
        super().__init__("%s: %s" % (code, detail) if detail else str(code))
        self.code = str(code)
        self.detail = str(detail)
        self.extra = dict(extra)


def normalize(code: str) -> str:
    code = str(code or "").strip().upper()
    if code in _CATALOG:
        return code
    return ALIASES.get(code, "UNKNOWN")


def issue(code: str, *, detail: str = "", source: str = "",
          raw_code: str = "") -> Issue:
    key = normalize(code)
    entry = _CATALOG.get(key, _CATALOG["UNKNOWN"])
    return Issue(code=key, title=entry["title"],
                 detail=detail or entry["detail"], hint=entry["hint"],
                 severity=entry["severity"], actions=tuple(entry["actions"]),
                 source=source, raw_code=raw_code or code)


def classify(exc: Exception, *, source: str = "") -> Issue:
    payload = getattr(exc, "payload", None)
    payload_code = payload.get("error_code") if isinstance(payload, dict) else ""
    code = payload_code or getattr(exc, "code", "") or type(exc).__name__
    detail = getattr(exc, "detail", "") or str(exc)
    if normalize(code) == "UNKNOWN":
        text = str(detail).lower()
        if "pin" in text and ("mismatch" in text or "不匹配" in text):
            code = "CERT_MISMATCH"
        elif "timed out" in text or "refused" in text or "unreachable" in text:
            code = "NETWORK_DOWN"
    return issue(code, detail=str(detail)[:220], source=source, raw_code=str(code))


def catalog() -> list[dict[str, Any]]:
    return [issue(code).to_dict() for code in _CATALOG]


def required_checks() -> dict[str, dict[str, Any]]:
    return {code: issue(code).to_dict() for code in REQUIRED_CODES}
