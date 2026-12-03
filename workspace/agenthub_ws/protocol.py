"""Host Controller <-> Guest Agent 受限认证协议 (K04 Phase 3).

设计约束（对应任务书第三阶段）:
1. 每个请求必须带 HMAC-SHA256 签名，密钥来自本机 secret 文件（0600）；
2. 请求带 UTC 时间戳 + 一次性 nonce，超时或重放直接拒绝；
3. capability token 只授予显式 scope 列表，服务端逐请求校验；
4. 服务只允许绑定回环/主机专用地址，未签名请求返回 401 且不泄露任何业务信息；
5. 不提供通用 shell，不提供任意路径读写，不共享主机整盘。

本模块不依赖第三方库。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

MAX_SKEW_SECONDS = 60.0
NONCE_TTL_SECONDS = 180.0
AGENT_VERSION = "0.1.0-k04"

# 所有可用 scope。新增 scope 必须同时出现在 GUEST_ALLOWED_SCOPES 与
# 对应 agent 端点的 required_scope 上，否则握手期即失败。
SCOPE_SCREEN_READ = "screen.read"
SCOPE_INPUT_CLICK = "input.click"
SCOPE_INPUT_KEY = "input.key"
SCOPE_INPUT_TYPE = "input.type"
SCOPE_PROC_INFO = "proc.info"
SCOPE_FILE_PUT = "file.put"
SCOPE_FILE_GET = "file.get"
SCOPE_EXEC_APP = "exec.app"
SCOPE_LIFECYCLE = "agent.lifecycle"

ALL_SCOPES = (
    SCOPE_SCREEN_READ,
    SCOPE_INPUT_CLICK,
    SCOPE_INPUT_KEY,
    SCOPE_INPUT_TYPE,
    SCOPE_PROC_INFO,
    SCOPE_FILE_PUT,
    SCOPE_FILE_GET,
    SCOPE_EXEC_APP,
    SCOPE_LIFECYCLE,
)


class ProtocolError(Exception):
    """协议层拒绝。code 用于测试断言，detail 不回流给未认证调用方。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


class AuthError(ProtocolError):
    pass


class ScopeDenied(ProtocolError):
    pass


def body_sha256(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def _mac(secret: bytes, method: str, path: str, ts: str, nonce: str, body_sha: str) -> str:
    payload = "\n".join([method.upper(), path, ts, nonce, body_sha]).encode("utf-8")
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Capability:
    """任务级授权令牌：绑定 task，限定 scope，限定生命周期。"""

    cap_id: str
    task_id: str
    scopes: tuple[str, ...]
    issued_at: float
    expires_at: float

    def allows(self, scope: str) -> bool:
        return scope in self.scopes

    def expired(self, now: float | None = None) -> bool:
        return (now or time.time()) > self.expires_at

    def to_dict(self) -> dict:
        return {
            "cap_id": self.cap_id,
            "task_id": self.task_id,
            "scopes": list(self.scopes),
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }

    @staticmethod
    def issue(task_id: str, scopes: Iterable[str], ttl_seconds: float = 3600.0) -> "Capability":
        unknown = [s for s in scopes if s not in ALL_SCOPES]
        if unknown:
            raise ProtocolError("E_SCOPE_UNKNOWN", f"unknown scopes: {unknown}")
        now = time.time()
        return Capability(
            cap_id="cap_" + secrets.token_hex(8),
            task_id=task_id,
            scopes=tuple(scopes),
            issued_at=now,
            expires_at=now + float(ttl_seconds),
        )

    @staticmethod
    def from_json(raw: dict) -> "Capability":
        return Capability(
            cap_id=str(raw["cap_id"]),
            task_id=str(raw["task_id"]),
            scopes=tuple(raw.get("scopes") or ()),
            issued_at=float(raw["issued_at"]),
            expires_at=float(raw["expires_at"]),
        )


class CapabilityStore:
    """服务端持有全部有效 capability；仅按 cap_id 查找，不接受客户端自述权限。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._caps: dict[str, Capability] = {}

    def add(self, cap: Capability) -> None:
        with self._lock:
            self._caps[cap.cap_id] = cap

    def get(self, cap_id: str) -> Capability | None:
        with self._lock:
            return self._caps.get(cap_id)

    def revoke(self, cap_id: str) -> bool:
        with self._lock:
            return self._caps.pop(cap_id, None) is not None

    def active(self) -> list[Capability]:
        now = time.time()
        with self._lock:
            return [c for c in self._caps.values() if not c.expired(now)]

    def load_json(self, path: str) -> int:
        data = json.loads(open(path, "r", encoding="utf-8").read())
        for item in data.get("capabilities", []):
            self.add(Capability.from_json(item))
        return len(data.get("capabilities", []))

    def dump_json(self, path: str) -> None:
        now = time.time()
        payload = {"schema": "k04.capabilities/1", "capabilities": [c.to_dict() for c in self.active() if not c.expired(now)]}
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)


class NonceCache:
    """一次性 nonce 缓存。内存实现，进程重启失效（重启后旧签名同样失效）。"""

    def __init__(self, ttl: float = NONCE_TTL_SECONDS) -> None:
        self._ttl = ttl
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}

    def check_and_store(self, nonce: str, now: float | None = None) -> bool:
        now = now or time.time()
        with self._lock:
            self._gc(now)
            if not nonce or nonce in self._seen:
                return False
            self._seen[nonce] = now
            return True

    def _gc(self, now: float) -> None:
        dead = [k for k, t in self._seen.items() if now - t > self._ttl]
        for k in dead:
            self._seen.pop(k, None)


def build_auth_headers(secret: bytes, method: str, path: str, body: bytes, cap: Capability,
                       now: float | None = None) -> dict[str, str]:
    ts = f"{now if now is not None else time.time():.3f}"
    nonce = secrets.token_hex(16)
    return {
        "X-AH-Nonce": nonce,
        "X-AH-Timestamp": ts,
        "X-AH-Signature": _mac(secret, method, path, ts, nonce, body_sha256(body)),
        "X-AH-Capability": cap.cap_id,
        "X-AH-Task": cap.task_id,
        "X-AH-Agent": AGENT_VERSION,
    }


def verify_request(
    secret: bytes,
    method: str,
    path: str,
    headers: dict[str, str],
    body: bytes,
    *,
    caps: CapabilityStore,
    nonces: NonceCache,
    required_scope: str,
    now: float | None = None,
    audit: Callable[[str, dict], None] | None = None,
) -> Capability:
    """校验顺序：时间戳 -> 签名 -> capability -> 作用域。任一失败抛出 ProtocolError。"""
    now = now if now is not None else time.time()
    lowered = {k.lower(): v for k, v in headers.items()}

    ts_raw = lowered.get("x-ah-timestamp", "")
    nonce = lowered.get("x-ah-nonce", "")
    sig = lowered.get("x-ah-signature", "")
    cap_id = lowered.get("x-ah-capability", "")

    if not (ts_raw and nonce and sig and cap_id):
        raise AuthError("E_AUTH_MISSING", "missing auth headers")

    try:
        ts = float(ts_raw)
    except ValueError as exc:
        raise AuthError("E_AUTH_BAD_TS", "timestamp not numeric") from exc

    if abs(now - ts) > MAX_SKEW_SECONDS:
        raise AuthError("E_SKEW", f"clock skew {abs(now - ts):.1f}s")

    expected = _mac(secret, method, path, ts_raw, nonce, body_sha256(body))
    if not hmac.compare_digest(expected, sig):
        raise AuthError("E_BAD_SIGNATURE")

    if not nonces.check_and_store(nonce, now):
        raise AuthError("E_REPLAY", "nonce already used")

    cap = caps.get(cap_id)
    if cap is None:
        raise AuthError("E_CAP_UNKNOWN", "capability not issued by this agent")
    if cap.expired(now):
        raise AuthError("E_CAP_EXPIRED")

    if not cap.allows(required_scope):
        raise ScopeDenied("E_SCOPE", f"capability lacks {required_scope}")

    if audit is not None:
        audit("auth_ok", {"path": path, "cap_id": cap_id, "task_id": cap.task_id,
                          "scope": required_scope, "nonce": nonce[:8] + ".."})
    return cap


def load_secret(path: str) -> bytes:
    """读取共享密钥并做最小权限校验。文件必须存在且不可被组/其他读取。"""
    if not os.path.exists(path):
        raise ProtocolError("E_SECRET_MISSING", f"secret file not found: {path}")
    st = os.stat(path)
    if os.name != "nt":
        if st.st_mode & 0o077:
            raise ProtocolError("E_SECRET_PERMS", "secret file must be 0600")
    raw = open(path, "rb").read().strip()
    if len(raw) < 32:
        raise ProtocolError("E_SECRET_WEAK", "secret must be >= 32 bytes")
    return raw


def generate_secret(path: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.exists(path):
        raise ProtocolError("E_SECRET_EXISTS", f"refuse to overwrite {path}")
    value = secrets.token_hex(32)
    # 先用低权限占位再写内容，避免窗口期可读
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(value + "\n")
    return path
