"""HTTP client for the local panel (used by the CLI and capture scripts)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from .errors import ErrorCode, WorkspaceError


class PanelClient(object):
    def __init__(self, config, host: Optional[str] = None, port: Optional[int] = None):
        self.config = config
        self.host = host or config.panel_host
        self.port = int(port or config.panel_port)
        self.cookie: Optional[str] = None
        self.token = self._read_token()

    @property
    def base(self) -> str:
        return "http://%s:%d" % (self.host, self.port)

    def _read_token(self) -> str:
        path = os.path.join(self.config.runtime_dir, "pair.token")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError:
            raise WorkspaceError(ErrorCode.INTERNAL,
                                 "找不到面板配对令牌（面板未运行？）: %s" % path)

    def pair(self) -> str:
        request = urllib.request.Request(self.base + "/", headers={"X-S05-Pair": self.token})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                set_cookie = response.headers.get("Set-Cookie") or ""
                for part in set_cookie.split(";"):
                    if part.strip().startswith("s05sid="):
                        self.cookie = part.strip()
                        return self.cookie
                raise WorkspaceError(ErrorCode.INTERNAL, "配对未返回会话 Cookie")
        except urllib.error.HTTPError as exc:
            raise WorkspaceError(ErrorCode.INTERNAL,
                                 "面板拒绝配对（HTTP %s）：确认面板已启动且令牌正确" % exc.code)

    def get(self, path: str) -> Dict[str, Any]:
        if not self.cookie:
            self.pair()
        request = urllib.request.Request(self.base + path, headers={"Cookie": self.cookie})
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise WorkspaceError(ErrorCode.INTERNAL, "面板返回 HTTP %s: %s" % (exc.code, path))

    def action(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self.cookie:
            self.pair()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.base + "/api/action", data=body, method="POST", headers={
            "Content-Type": "application/json",
            "X-S05-Panel": "1",
            "Cookie": self.cookie,
        })
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise WorkspaceError(ErrorCode.INTERNAL, "面板返回 HTTP %s" % exc.code)
