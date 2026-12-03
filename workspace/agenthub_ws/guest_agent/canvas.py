"""零依赖 PNG 编码 + Windows GDI 离屏画布 / 屏幕抓取。

用途：
- 合成 Guest 的"虚拟屏"（phase 5 合成测试，不依赖真实 VM）；
- Guest Agent 在客体内部抓自己的屏幕（不抓 VMware 宿主窗口，不需要窗口焦点）。

注意：本模块只做"画"和"抓"，不做任何输入注入。输入注入只存在于
guest_agent/input_exec.py，且仅在客体侧调用。
"""
from __future__ import annotations

import ctypes
import os
import struct
import zlib

IS_WINDOWS = os.name == "nt" and hasattr(ctypes, "windll")


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """把 top-down RGB 原始像素编码为 PNG（color type 2）。"""
    stride = width * 3
    if len(rgb) != stride * height:
        raise ValueError(f"rgb size {len(rgb)} != {stride * height}")
    raw = bytearray((stride + 1) * height)
    src = memoryview(rgb)
    for y in range(height):
        off = y * stride
        dst = y * (stride + 1)
        raw[dst] = 0  # filter: none
        raw[dst + 1:dst + 1 + stride] = src[off:off + stride]
    comp = zlib.compress(bytes(raw), 6)

    def chunk(typ: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", comp) + chunk(b"IEND", b"")


def _bgra_to_rgb(bits: bytes, width: int, height: int) -> bytes:
    """32bpp BGRA（无行填充）转 RGB。用切片赋值，避免逐像素 Python 循环。"""
    mv = memoryview(bits)
    out = bytearray(width * height * 3)
    out[0::3] = bytes(mv[2::4])  # R
    out[1::3] = bytes(mv[1::4])  # G
    out[2::3] = bytes(mv[0::4])  # B
    return bytes(out)


_GDI = None
_USER = None
_C = ctypes


class _BMIH(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BMI(ctypes.Structure):
    _fields_ = [("bmiHeader", _BMIH), ("bmiColors", ctypes.c_uint32 * 3)]


def _bind(dll, name: str, restype, argtypes):
    fn = getattr(dll, name)
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


def _ensure_gdi():
    global _GDI, _USER
    if _GDI is not None:
        return _GDI, _USER
    if not IS_WINDOWS:
        raise RuntimeError("GDI unavailable")
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)
    P = ctypes.c_void_p
    I = ctypes.c_int
    U = ctypes.c_uint
    _GDI = {
        "CreateCompatibleDC": _bind(gdi, "CreateCompatibleDC", P, [P]),
        "CreateDIBSection": _bind(gdi, "CreateDIBSection", P, [P, ctypes.POINTER(_BMI), U, ctypes.POINTER(P), P, U]),
        "SelectObject": _bind(gdi, "SelectObject", P, [P, P]),
        "DeleteObject": _bind(gdi, "DeleteObject", I, [P]),
        "DeleteDC": _bind(gdi, "DeleteDC", I, [P]),
        "CreateSolidBrush": _bind(gdi, "CreateSolidBrush", P, [U]),
        "CreatePen": _bind(gdi, "CreatePen", P, [I, I, U]),
        "SetBkMode": _bind(gdi, "SetBkMode", I, [P, I]),
        "SetTextColor": _bind(gdi, "SetTextColor", U, [P, U]),
        "SetStretchBltMode": _bind(gdi, "SetStretchBltMode", I, [P, I]),
        "StretchBlt": _bind(gdi, "StretchBlt", I, [P, I, I, I, I, P, I, I, I, I, U]),
        "BitBlt": _bind(gdi, "BitBlt", I, [P, I, I, I, I, P, I, I, U]),
        "Rectangle": _bind(gdi, "Rectangle", I, [P, I, I, I, I]),
        # TextOut / CreateFont 由 gdi32 导出，不在 user32
        "TextOutA": _bind(gdi, "TextOutA", I, [P, I, I, ctypes.c_char_p, I]),
        "CreateFontA": _bind(gdi, "CreateFontA", P, [I] * 13 + [ctypes.c_char_p]),
    }
    _USER = {
        "GetDC": _bind(user, "GetDC", P, [P]),
        "ReleaseDC": _bind(user, "ReleaseDC", I, [P, P]),
        "GetSystemMetrics": _bind(user, "GetSystemMetrics", I, [I]),
    }
    return _GDI, _USER


def _colorref(rgb: tuple[int, int, int]) -> int:
    r, g, b = rgb
    return (b << 16) | (g << 8) | r


class Canvas:
    """Windows GDI 离屏画布。非 Windows 上退化为纯色块（无文字）。"""

    def __init__(self, width: int, height: int):
        self.width = width
        self.height = height
        self._fonts: dict[tuple[int, bool], int] = {}
        if IS_WINDOWS:
            gdi, _ = _ensure_gdi()
            self._hdc = gdi["CreateCompatibleDC"](None)
            bmi = _BMI()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BMIH)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height  # top-down
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0
            bits = ctypes.c_void_p()
            self._bmp = gdi["CreateDIBSection"](self._hdc, ctypes.byref(bmi), 0,
                                                ctypes.byref(bits), None, 0)
            if not self._bmp:
                raise OSError("CreateDIBSection failed")
            self._bits = bits
            gdi["SelectObject"](self._hdc, self._bmp)
            gdi["SetBkMode"](self._hdc, 1)
        else:
            self._hdc = None
            self._buf = bytearray(b"\x11\x14\x1a" * (width * height))

    def fill(self, rgb: tuple[int, int, int]) -> None:
        gdi, _ = _ensure_gdi()
        col = _colorref(rgb)
        brush = gdi["CreateSolidBrush"](col)
        old = gdi["SelectObject"](self._hdc, brush)
        gdi["Rectangle"](self._hdc, 0, 0, self.width + 1, self.height + 1)
        gdi["SelectObject"](self._hdc, old)
        gdi["DeleteObject"](brush)

    def rect(self, x: int, y: int, w: int, h: int, rgb: tuple[int, int, int], fill: bool = True) -> None:
        gdi, _ = _ensure_gdi()
        col = _colorref(rgb)
        if fill:
            brush = gdi["CreateSolidBrush"](col)
            pen = gdi["CreatePen"](0, 1, col)
            old_b = gdi["SelectObject"](self._hdc, brush)
            old_p = gdi["SelectObject"](self._hdc, pen)
            gdi["Rectangle"](self._hdc, x, y, x + w, y + h)
            gdi["SelectObject"](self._hdc, old_b)
            gdi["SelectObject"](self._hdc, old_p)
            gdi["DeleteObject"](brush)
            gdi["DeleteObject"](pen)
        else:
            pen = gdi["CreatePen"](0, 1, col)
            old_p = gdi["SelectObject"](self._hdc, pen)
            gdi["Rectangle"](self._hdc, x, y, x + w, y + h)
            gdi["SelectObject"](self._hdc, old_p)
            gdi["DeleteObject"](pen)

    def text(self, x: int, y: int, s: str, rgb: tuple[int, int, int] = (226, 232, 240),
             size: int = 16, bold: bool = False) -> None:
        gdi, _ = _ensure_gdi()
        key = (size, bold)
        font = self._fonts.get(key)
        if font is None:
            font = gdi["CreateFontA"](
                size, 0, 0, 0, 700 if bold else 400, 0, 0, 0, 1, 0, 0, 0, 0, b"Consolas"
            )
            self._fonts[key] = font
        old = gdi["SelectObject"](self._hdc, font)
        gdi["SetTextColor"](self._hdc, _colorref(rgb))
        raw = s.encode("ascii", "replace")
        gdi["TextOutA"](self._hdc, int(x), int(y), raw, len(raw))
        gdi["SelectObject"](self._hdc, old)

    def to_png(self) -> bytes:
        if IS_WINDOWS:
            gdi, _ = _ensure_gdi()
            raw = ctypes.string_at(self._bits, self.width * self.height * 4)
            return encode_png(self.width, self.height, _bgra_to_rgb(raw, self.width, self.height))
        return encode_png(self.width, self.height, bytes(self._buf))

    def close(self) -> None:
        if IS_WINDOWS and getattr(self, "_hdc", None):
            gdi, _ = _ensure_gdi()
            for f in self._fonts.values():
                gdi["DeleteObject"](f)
            self._fonts.clear()
            if self._bmp:
                gdi["DeleteObject"](self._bmp)
            gdi["DeleteDC"](self._hdc)
            self._bmp = None
            self._hdc = None


def screen_size() -> tuple[int, int]:
    if not IS_WINDOWS:
        return (1280, 720)
    _, user = _ensure_gdi()
    return (int(user["GetSystemMetrics"](0)), int(user["GetSystemMetrics"](1)))


def enable_dpi_awareness() -> None:
    if not IS_WINDOWS:
        return
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(1)
    except Exception:
        pass


def capture_screen_png(max_width: int = 1280) -> tuple[bytes, int, int]:
    """抓取当前进程所在会话的整屏（客体内部），等比缩放到 max_width。

    不依赖 VMware 窗口、不要求窗口有焦点，因此不会把宿主前台窗口抢走。
    """
    if not IS_WINDOWS:
        raise RuntimeError("screen capture requires Windows GDI")
    gdi, user = _ensure_gdi()
    enable_dpi_awareness()
    sw, sh = screen_size()
    scale = min(1.0, max_width / float(sw))
    tw, th = max(1, int(sw * scale)), max(1, int(sh * scale))

    src = user["GetDC"](None)
    mem = gdi["CreateCompatibleDC"](src)
    bmi = _BMI()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BMIH)
    bmi.bmiHeader.biWidth = tw
    bmi.bmiHeader.biHeight = -th
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0
    bits = ctypes.c_void_p()
    bmp = gdi["CreateDIBSection"](mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    gdi["SelectObject"](mem, bmp)
    gdi["SetStretchBltMode"](mem, 4)  # HALFTONE
    gdi["StretchBlt"](mem, 0, 0, tw, th, src, 0, 0, sw, sh, 0x00CC0020)  # SRCCOPY
    raw = ctypes.string_at(bits, tw * th * 4)
    gdi["DeleteObject"](bmp)
    gdi["DeleteDC"](mem)
    user["ReleaseDC"](None, src)
    return encode_png(tw, th, _bgra_to_rgb(raw, tw, th)), tw, th
