"""Process identity (PID + start time), window enumeration, DWM bounds, and overlay window flags."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass

from .dpi import ensure_dpi_aware

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000

GA_ROOT = 2


@dataclass(frozen=True)
class TargetBinding:
    pid: int
    start_time: int
    exe_name: str = ""


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    exe_name: str
    left: int
    top: int
    right: int
    bottom: int
    minimized: bool
    cloaked: bool

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.width, self.height)


def process_start_time(pid: int) -> int | None:
    """Return Windows FILETIME creation timestamp (100-ns ticks) or None if exited/inaccessible."""
    if sys.platform != "win32" or pid <= 0:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        exit_code = wintypes.DWORD(0)
        # STILL_ACTIVE == 259
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and exit_code.value != 259:
            return None
        creation = wintypes.FILETIME()
        exit_t = wintypes.FILETIME()
        kernel_t = wintypes.FILETIME()
        user_t = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel_t), ctypes.byref(user_t)
        ):
            return None
        return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def process_image_name(pid: int) -> str:
    """Return executable basename (without .exe) for pid, or empty string."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        base = os.path.basename(buf.value)
        return os.path.splitext(base)[0]
    finally:
        kernel32.CloseHandle(handle)


def verify_binding(binding: TargetBinding) -> bool:
    """Fail-closed PID + start_time verification."""
    t = process_start_time(binding.pid)
    return t is not None and t == binding.start_time


def _window_rect(user32, dwmapi, hwnd: int) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    hr = dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(rect),
        ctypes.sizeof(rect),
    )
    if hr == 0:
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    return None


def enumerate_windows(include_own_pid: bool = False) -> list[WindowInfo]:
    """Enumerate visible, non-cloaked top-level windows in Z-order (topmost first)."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    own_pid = os.getpid()
    pid_names: dict[int, str] = {}
    out: list[WindowInfo] = []

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        minimized = bool(user32.IsIconic(hwnd))
        if minimized:
            return True
        cloaked_val = wintypes.DWORD(0)
        cloaked = False
        if (
            dwmapi.DwmGetWindowAttribute(
                hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked_val), ctypes.sizeof(cloaked_val)
            )
            == 0
        ):
            cloaked = bool(cloaked_val.value)
        if cloaked:
            return True

        pid_val = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        if pid <= 0 or (not include_own_pid and pid == own_pid):
            return True

        bounds = _window_rect(user32, dwmapi, int(hwnd))
        if not bounds:
            return True
        l, t, r, b = bounds
        if r - l < 2 or b - t < 2:
            return True

        tlen = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if tlen > 0:
            buf = ctypes.create_unicode_buffer(min(tlen + 1, 512))
            user32.GetWindowTextW(hwnd, buf, len(buf))
            title = buf.value

        exe = pid_names.get(pid)
        if exe is None:
            exe = process_image_name(pid)
            pid_names[pid] = exe

        # Skip invisible desktop/shell frame hosts without title unless exe known
        if not title and exe.lower() in ("", "shellexperiencehost", "searchhost", "textinputhost"):
            return True

        out.append(
            WindowInfo(
                hwnd=int(hwnd),
                pid=pid,
                title=title,
                exe_name=exe,
                left=l,
                top=t,
                right=r,
                bottom=b,
                minimized=minimized,
                cloaked=cloaked,
            )
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return out


def list_running_apps() -> list[str]:
    """Return deduplicated visible running app names (executable basenames)."""
    seen: dict[str, str] = {}
    for w in enumerate_windows():
        if w.exe_name:
            k = w.exe_name.lower()
            if k not in seen:
                seen[k] = w.exe_name
    return sorted(seen.values(), key=str.lower)


def find_target(name: str) -> TargetBinding | None:
    """Bind to the topmost visible window matching app name (exe name or window title)."""
    needle = name.strip().lower()
    if needle.endswith(".exe"):
        needle = needle[:-4]
    if not needle:
        return None
    if needle.startswith("pid:"):
        try:
            pid = int(needle[4:])
            st = process_start_time(pid)
            if st is None:
                return None
            return TargetBinding(pid=pid, start_time=st, exe_name=process_image_name(pid))
        except ValueError:
            return None

    for w in enumerate_windows():
        exe = w.exe_name.lower()
        if exe == needle or (needle in w.title.lower() and len(needle) >= 3):
            st = process_start_time(w.pid)
            if st is not None:
                return TargetBinding(pid=w.pid, start_time=st, exe_name=w.exe_name)
    return None


def foreground_window_info() -> tuple[int, int, str]:
    """Return (hwnd, pid, exe_name) of the current foreground window."""
    if sys.platform != "win32":
        return (0, 0, "")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return (0, 0, "")
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    p = int(pid.value)
    return (int(hwnd), p, process_image_name(p))


def window_at_point(x: int, y: int) -> tuple[int, int]:
    """Return (root_hwnd, pid) under physical screen coordinates (x, y)."""
    if sys.platform != "win32":
        return (0, 0)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    if not hwnd:
        return (0, 0)
    root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
    return (int(root), int(pid.value))


def set_overlay_flags(hwnd: int, click_through: bool = True, exclude_from_capture: bool = True) -> None:
    """Configure Win32 layered, topmost, non-activating, click-through, and capture-exclusion flags."""
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

    style = user32.GetWindowLongPtrW(wintypes.HWND(hwnd), GWL_EXSTYLE)
    style |= WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE
    if click_through:
        style |= WS_EX_TRANSPARENT
    else:
        style &= ~WS_EX_TRANSPARENT
    user32.SetWindowLongPtrW(wintypes.HWND(hwnd), GWL_EXSTYLE, style)
    user32.SetWindowDisplayAffinity(
        wintypes.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE if exclude_from_capture else WDA_NONE
    )
