"""Low-level Windows keyboard & mouse hooks: Esc-twice emergency stop, single-Esc draw clear, takeover, and global push-to-talk hotkey."""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable

from . import OUR_TAG

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14

WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_MOUSEHWHEEL = 0x020E

VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_LWIN = 0x5B
VK_RWIN = 0x5C

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


_HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


def parse_shortcut(spec: str) -> tuple[set[str], int]:
    """Parse shortcut string like 'ctrl+space' or 'ctrl+shift+space' into (modifiers, main_vk)."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    mods: set[str] = set()
    main_vk = VK_SPACE
    vk_map = {
        "space": VK_SPACE,
        "tab": 0x09,
        "enter": 0x0D,
        "return": 0x0D,
        "f1": 0x70,
        "f2": 0x71,
        "f3": 0x72,
        "f4": 0x73,
        "f5": 0x74,
        "f6": 0x75,
        "f7": 0x76,
        "f8": 0x77,
        "f9": 0x78,
        "f10": 0x79,
        "f11": 0x7A,
        "f12": 0x7B,
    }
    for p in parts:
        if p in ("ctrl", "control"):
            mods.add("ctrl")
        elif p == "shift":
            mods.add("shift")
        elif p in ("alt", "option"):
            mods.add("alt")
        elif p in ("win", "cmd", "super"):
            mods.add("win")
        elif p in vk_map:
            main_vk = vk_map[p]
        elif len(p) == 1 and p.isalnum():
            main_vk = ord(p.upper())
    return mods, main_vk


class GlobalInputMonitor:
    """Thread-safe global WH_KEYBOARD_LL + WH_MOUSE_LL monitor."""

    def __init__(
        self,
        talk_shortcut: str = "ctrl+space",
        pointer_tolerance: str = "normal",
        on_escape_once: Callable[[], None] | None = None,
        on_escape_twice: Callable[[], None] | None = None,
        on_user_takeover: Callable[[], None] | None = None,
        on_talk_down: Callable[[], None] | None = None,
        on_talk_up: Callable[[], None] | None = None,
    ) -> None:
        self.on_escape_once = on_escape_once
        self.on_escape_twice = on_escape_twice
        self.on_user_takeover = on_user_takeover
        self.on_talk_down = on_talk_down
        self.on_talk_up = on_talk_up
        self.pointer_tolerance = pointer_tolerance
        self._talk_mods, self._talk_vk = parse_shortcut(talk_shortcut)

        self._down_mods: set[str] = set()
        self._talk_active = False
        self._talk_down_at = 0.0
        self._last_esc_t = 0.0
        self._last_mouse_pt: tuple[int, int] | None = None
        self._mouse_drift_accum = 0.0
        self._takeover_armed = False
        self._thread: threading.Thread | None = None
        self._hook_tid: int | None = None
        self._ready = threading.Event()
        self.error: str | None = None

    def set_talk_shortcut(self, spec: str) -> None:
        self._talk_mods, self._talk_vk = parse_shortcut(spec)

    def set_pointer_tolerance(self, mode: str) -> None:
        self.pointer_tolerance = mode

    def arm_takeover(self, armed: bool) -> None:
        self._takeover_armed = armed
        self._mouse_drift_accum = 0.0
        self._last_mouse_pt = None

    def start(self) -> None:
        if sys.platform != "win32" or self._thread is not None:
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="winflow-input-hooks", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        if sys.platform != "win32":
            return
        tid = self._hook_tid
        if tid:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW(int(tid), WM_QUIT, 0, 0)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._hook_tid = None

    def _update_mod_state(self, vk: int, is_down: bool) -> None:
        mod = None
        if vk in (VK_LCONTROL, VK_RCONTROL):
            mod = "ctrl"
        elif vk in (VK_LSHIFT, VK_RSHIFT):
            mod = "shift"
        elif vk in (VK_LMENU, VK_RMENU):
            mod = "alt"
        elif vk in (VK_LWIN, VK_RWIN):
            mod = "win"
        if mod:
            if is_down:
                self._down_mods.add(mod)
            else:
                self._down_mods.discard(mod)

    def _handle_key(self, wparam: int, vk: int, extra: int) -> bool:
        """Process key event. Returns True to swallow (only for active talk main key), False to pass through."""
        if extra == OUR_TAG:
            return False
        is_down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
        is_up = wparam in (WM_KEYUP, WM_SYSKEYUP)
        self._update_mod_state(vk, is_down)

        # Escape handling
        if is_down and vk == VK_ESCAPE:
            now = time.monotonic()
            if now - self._last_esc_t <= 1.0:
                self._last_esc_t = 0.0
                if self.on_escape_twice:
                    threading.Thread(target=self.on_escape_twice, daemon=True).start()
            else:
                self._last_esc_t = now
                if self.on_escape_once:
                    threading.Thread(target=self.on_escape_once, daemon=True).start()
            return False

        # Push-to-talk hotkey handling
        if vk == self._talk_vk:
            if is_down and not self._talk_active and self._talk_mods.issubset(self._down_mods):
                self._talk_active = True
                self._talk_down_at = time.monotonic()
                if self.on_talk_down:
                    threading.Thread(target=self.on_talk_down, daemon=True).start()
                return True
            if is_up and self._talk_active:
                self._talk_active = False
                held_s = max(0.0, time.monotonic() - self._talk_down_at)
                if self.on_talk_up:
                    threading.Thread(target=self.on_talk_up, args=(held_s,), daemon=True).start()
                return True
            if self._talk_active and is_down:
                return True

        if self._talk_active and is_up and not self._talk_mods.issubset(self._down_mods):
            self._talk_active = False
            held_s = max(0.0, time.monotonic() - self._talk_down_at)
            if self.on_talk_up:
                threading.Thread(target=self.on_talk_up, args=(held_s,), daemon=True).start()

        # Takeover on real user keystroke (ignoring bare modifier presses for talk)
        if is_down and self._takeover_armed and vk not in (
            VK_LCONTROL, VK_RCONTROL, VK_LSHIFT, VK_RSHIFT, VK_LMENU, VK_RMENU, VK_LWIN, VK_RWIN
        ):
            self._takeover_armed = False
            if self.on_user_takeover:
                threading.Thread(target=self.on_user_takeover, daemon=True).start()
        return False

    def _handle_mouse(self, wparam: int, x: int, y: int, extra: int) -> None:
        if extra == OUR_TAG:
            if wparam == WM_MOUSEMOVE:
                self._last_mouse_pt = (x, y)
            return
        if not self._takeover_armed:
            return
        if wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_XBUTTONDOWN, WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            self._takeover_armed = False
            if self.on_user_takeover:
                threading.Thread(target=self.on_user_takeover, daemon=True).start()
            return
        if wparam == WM_MOUSEMOVE:
            if self._last_mouse_pt is None:
                self._last_mouse_pt = (x, y)
                return
            dx = x - self._last_mouse_pt[0]
            dy = y - self._last_mouse_pt[1]
            self._last_mouse_pt = (x, y)
            dist = math.hypot(dx, dy)
            threshold = 65.0 if self.pointer_tolerance == "assistive" else 18.0
            self._mouse_drift_accum += dist
            if self._mouse_drift_accum >= threshold:
                self._takeover_armed = False
                if self.on_user_takeover:
                    threading.Thread(target=self.on_user_takeover, daemon=True).start()

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HANDLE
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HANDLE

        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        def kb_cb(n_code, wparam, lparam):
            if n_code >= 0:
                try:
                    info = _KBDLLHOOKSTRUCT.from_address(int(lparam))
                    if self._handle_key(int(wparam), int(info.vkCode), int(info.dwExtraInfo)):
                        return 1
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        def ms_cb(n_code, wparam, lparam):
            if n_code >= 0:
                try:
                    info = _MSLLHOOKSTRUCT.from_address(int(lparam))
                    self._handle_mouse(int(wparam), int(info.pt.x), int(info.pt.y), int(info.dwExtraInfo))
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        kb_ref = _HOOKPROC(kb_cb)
        ms_ref = _HOOKPROC(ms_cb)
        hmod = kernel32.GetModuleHandleW(None)
        hk_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_ref, hmod, 0)
        if not hk_kb:
            self.error = f"Keyboard hook failed ({ctypes.get_last_error()})"
            self._ready.set()
            return
        hk_ms = user32.SetWindowsHookExW(WH_MOUSE_LL, ms_ref, hmod, 0)
        if not hk_ms:
            user32.UnhookWindowsHookEx(hk_kb)
            self.error = f"Mouse hook failed ({ctypes.get_last_error()})"
            self._ready.set()
            return

        self._hook_tid = int(kernel32.GetCurrentThreadId())
        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            user32.UnhookWindowsHookEx(hk_kb)
            user32.UnhookWindowsHookEx(hk_ms)
            self._hook_tid = None
