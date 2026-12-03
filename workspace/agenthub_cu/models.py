"""数据模型：窗口、截图、动作结果的统一形状。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class WindowInfo:
    hwnd: int
    title: str = ""
    class_name: str = ""
    pid: int = 0
    exe: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    client_rect: dict = field(default_factory=dict)
    client_origin: dict = field(default_factory=dict)
    visible: bool = True
    is_foreground: bool = False

    def to_dict(self) -> dict:
        return {"hwnd": int(self.hwnd), "title": self.title, "class": self.class_name,
                "pid": int(self.pid), "exe": self.exe,
                "rect": {"left": self.rect[0], "top": self.rect[1],
                         "width": self.rect[2], "height": self.rect[3]},
                "client_rect": self.client_rect, "client_origin": self.client_origin,
                "visible": self.visible, "is_foreground": self.is_foreground}

    @staticmethod
    def from_dict(raw: dict) -> "WindowInfo":
        rect = raw.get("rect") or {}
        if isinstance(rect, dict):
            box = (int(rect.get("left", 0)), int(rect.get("top", 0)),
                   int(rect.get("width", 0)), int(rect.get("height", 0)))
        else:
            box = tuple(int(v) for v in rect)[:4]
        return WindowInfo(hwnd=int(raw.get("hwnd") or 0), title=str(raw.get("title") or ""),
                          class_name=str(raw.get("class_name") or raw.get("class") or ""),
                          pid=int(raw.get("pid") or 0), exe=str(raw.get("exe") or ""),
                          rect=box, client_rect=dict(raw.get("client_rect") or {}),
                          client_origin=dict(raw.get("client_origin") or {}),
                          visible=bool(raw.get("visible", True)),
                          is_foreground=bool(raw.get("is_foreground", False)))


@dataclass
class Screenshot:
    screenshot_id: str
    path: str
    width: int
    height: int
    bytes: int
    sha256: str = ""
    format: str = "png"

    def to_dict(self) -> dict:
        return {"screenshot_id": self.screenshot_id, "path": self.path,
                "width": self.width, "height": self.height, "bytes": self.bytes,
                "sha256": self.sha256, "format": self.format}


@dataclass
class ActionResult:
    ok: bool
    action: str
    backend: str = ""
    detail: dict = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)
    screenshot_id: str | None = None

    def to_dict(self) -> dict:
        return {"ok": self.ok, "action": self.action, "backend": self.backend,
                "detail": self.detail, "evidence": self.evidence,
                "screenshot_id": self.screenshot_id}


def evidence_path(base: Path, name: str) -> str:
    path = Path(base) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)
