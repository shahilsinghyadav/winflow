"""Per-Monitor DPI v2 initialization and physical display enumeration."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass

_DPI_AWARE = False

MONITORINFOF_PRIMARY = 1


@dataclass(frozen=True)
class DisplayRect:
    id: int
    left: int
    top: int
    width: int
    height: int
    scale: float
    primary: bool

    def to_protocol(self) -> dict:
        return {
            "id": self.id,
            "width_pt": float(self.width),
            "height_pt": float(self.height),
            "scale": float(self.scale),
            "origin": [float(self.left), float(self.top)],
        }


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


def ensure_dpi_aware() -> None:
    """Enable Per-Monitor DPI Awareness v2 once per process."""
    global _DPI_AWARE
    if _DPI_AWARE or sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    set_ctx = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if set_ctx:
        set_ctx.argtypes = [ctypes.c_void_p]
        set_ctx.restype = wintypes.BOOL
        if set_ctx(ctypes.c_void_p(-4)):
            _DPI_AWARE = True
            return
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
    shcore.SetProcessDpiAwareness.restype = ctypes.c_long
    if shcore.SetProcessDpiAwareness(2) == 0:
        _DPI_AWARE = True
        return
    _DPI_AWARE = True


def enumerate_displays() -> list[DisplayRect]:
    """Return physical display rectangles ordered with primary display as id=1."""
    if sys.platform != "win32":
        return [DisplayRect(id=1, left=0, top=0, width=1920, height=1080, scale=1.0, primary=True)]
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    shcore.GetDpiForMonitor.argtypes = [
        wintypes.HMONITOR,
        ctypes.c_int,
        ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(wintypes.UINT),
    ]
    shcore.GetDpiForMonitor.restype = ctypes.c_long

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), MONITORENUMPROC, wintypes.LPARAM]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL

    raw: list[tuple[bool, int, int, int, int, float]] = []

    def _cb(hmon, _hdc, _lprc, _lparam):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            w = max(1, int(r.right - r.left))
            h = max(1, int(r.bottom - r.top))
            primary = bool(info.dwFlags & MONITORINFOF_PRIMARY)
            dpi_x = wintypes.UINT(96)
            dpi_y = wintypes.UINT(96)
            scale = 1.0
            try:
                if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
                    scale = round(max(1.0, dpi_x.value / 96.0), 2)
            except Exception:
                pass
            raw.append((primary, int(r.left), int(r.top), w, h, scale))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    if not raw:
        return [DisplayRect(id=1, left=0, top=0, width=1920, height=1080, scale=1.0, primary=True)]

    # Put primary monitor first so id=1 is always primary, matching Freefall Windows convention.
    raw.sort(key=lambda item: (not item[0], item[1], item[2]))
    return [
        DisplayRect(id=idx + 1, left=left, top=top, width=w, height=h, scale=scale, primary=primary)
        for idx, (primary, left, top, w, h, scale) in enumerate(raw)
    ]


def cursor_position() -> tuple[int, int]:
    """Return current cursor position in physical screen coordinates."""
    if sys.platform != "win32":
        return (0, 0)
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    pt = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return (0, 0)
