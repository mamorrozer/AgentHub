"""Start / stop the local synthetic site (node, localhost only)."""
from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Optional

from .errors import ErrorCode, WorkspaceError

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "fixtures", "site", "server.mjs")


class SiteServer(object):
    def __init__(self, config, port: Optional[int] = None):
        self.config = config
        self.port = int(port or config.site_port)
        self.proc: Optional[subprocess.Popen] = None
        self.url = ""
        self.log_path = os.path.join(config.logs_dir, "site.log")

    def start(self, timeout: float = 15.0) -> str:
        if not os.path.isfile(SCRIPT):
            raise WorkspaceError(ErrorCode.INTERNAL, "合成站点脚本缺失: %s" % SCRIPT)
        os.makedirs(self.config.logs_dir, exist_ok=True)
        last_error = ""
        for attempt in range(3):
            if self._spawn():
                return self.url
            last_error = self._read_tail()
            time.sleep(1.0 + attempt)
        raise WorkspaceError(ErrorCode.INTERNAL, "合成站点启动失败",
                             details={"port": self.port, "log": self.log_path, "lastError": last_error})

    def _spawn(self) -> bool:
        env = dict(os.environ)
        env["S05_SITE_PORT"] = str(self.port)
        env["PYTHONUTF8"] = "1"
        handle = open(self.log_path, "a", encoding="utf-8", errors="replace")
        self.proc = subprocess.Popen([self.config.node_exe, SCRIPT], stdout=subprocess.PIPE,
                                     stderr=handle, env=env, cwd=os.path.dirname(SCRIPT),
                                     creationflags=CREATE_NO_WINDOW)
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if self.proc.poll() is not None:
                return False
            line = self.proc.stdout.readline() if self.proc.stdout else b""
            if not line:
                time.sleep(0.05)
                continue
            text = line.decode("utf-8", "replace").strip()
            match = re.search(r"(http://\S+)", text)
            if match:
                self.url = match.group(1)
                return True
        return False

    def _read_tail(self) -> str:
        try:
            with open(self.log_path, "r", encoding="utf-8", errors="replace") as handle:
                return "".join(handle.readlines()[-4:])[-300:]
        except OSError:
            return ""

    def alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def stop(self) -> None:
        if not self.proc:
            return
        if self.proc.poll() is None:
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=5, creationflags=CREATE_NO_WINDOW)
                except (subprocess.TimeoutExpired, OSError):
                    pass
                if self.proc.poll() is None:
                    try:
                        self.proc.kill()
                    except OSError:
                        pass
            else:
                self.proc.terminate()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
