"""Windows input executor supporting Dry-run, Guide refusal, Background (UIA + posted messages), and Drive (SendInput)."""

from __future__ import annotations

import base64
import ctypes
import io
import sys
import time
from ctypes import wintypes
from typing import Any, Callable

from PIL import Image

from . import OUR_TAG
from .dpi import DisplayRect, ensure_dpi_aware, enumerate_displays
from .uia import UIAClient
from .windows import (
    TargetBinding,
    enumerate_windows,
    foreground_window_info,
    verify_binding,
    window_at_point,
)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102

MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MK_MBUTTON = 0x0010
WHEEL_DELTA = 120

ULONG_PTR = ctypes.c_size_t


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


VK_NAMES: dict[str, int] = {
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
    **{c: ord(c) for c in "0123456789"},
    "=": 0xBB,
    "+": 0xBB,
    "-": 0xBD,
    "[": 0xDB,
    "]": 0xDD,
    "'": 0xDE,
    ";": 0xBA,
    "\\": 0xDC,
    ",": 0xBC,
    "/": 0xBF,
    ".": 0xBE,
    "`": 0xC0,
    "return": 0x0D,
    "enter": 0x0D,
    "tab": 0x09,
    "space": 0x20,
    "delete": 0x08,
    "backspace": 0x08,
    "escape": 0x1B,
    "esc": 0x1B,
    "forwarddelete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "capslock": 0x14,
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
    "volumeup": 0xAF,
    "volumedown": 0xAE,
    "mute": 0xAD,
    "cmd": 0x5B,
    "win": 0x5B,
    "super": 0x5B,
    "shift": 0xA0,
    "option": 0xA4,
    "alt": 0xA4,
    "control": 0xA2,
    "ctrl": 0xA2,
    "rightcmd": 0x5C,
    "rightshift": 0xA1,
    "rightoption": 0xA5,
    "rightcontrol": 0xA3,
}

EXTENDED_VKS = frozenset(
    {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x90, 0x2C, 0x91, 0x5B, 0x5C, 0xA3, 0xA5}
)
MODIFIER_VKS = (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C)

GUIDE_SAFE_VERBS = frozenset(
    {
        "say",
        "done",
        "note",
        "task",
        "wait",
        "inspect",
        "point",
        "box",
        "highlight",
        "circle",
        "ellipse",
        "line",
        "arrow",
        "stroke",
        "step",
        "label",
        "card",
        "text",
        "pen",
        "marker",
        "erase",
        "clear",
        "answer",
        "ink",
    }
)


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = _MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
    return inp


def _key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = _KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
    return inp


def _extract_press_keys(args: dict[str, Any]) -> list[str]:
    """Read normalized key names from Freefall's `press` command args (`keys` list or fallback `combo`)."""
    keys = args.get("keys")
    if isinstance(keys, (list, tuple)):
        return [str(k).strip().lower() for k in keys if str(k).strip()]
    combo = str(args.get("combo", "")).strip().lower()
    return [p.strip() for p in combo.split("+") if p.strip()]


def _copy_png_to_clipboard(png_b64: str) -> None:
    """Decode base64 PNG and place CF_DIB on the Windows clipboard."""
    if sys.platform != "win32":
        return
    raw = base64.b64decode(png_b64)
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    bmp_buf = io.BytesIO()
    img.save(bmp_buf, format="BMP")
    dib_bytes = bmp_buf.getvalue()[14:]  # strip 14-byte BITMAPFILEHEADER

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL

    GMEM_MOVEABLE = 0x0002
    CF_DIB = 8
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_bytes))
    if not hmem:
        raise OSError("GlobalAlloc failed for clipboard")
    ptr = kernel32.GlobalLock(hmem)
    ctypes.memmove(ptr, dib_bytes, len(dib_bytes))
    kernel32.GlobalUnlock(hmem)
    if not user32.OpenClipboard(None):
        raise OSError("OpenClipboard failed")
    try:
        user32.EmptyClipboard()
        user32.SetClipboardData(CF_DIB, hmem)
    finally:
        user32.CloseClipboard()


class WindowsExecutor:
    """Executes WireCommands in dry-run, guide, background, or drive mode."""

    def __init__(self, uia: UIAClient) -> None:
        ensure_dpi_aware()
        self.uia = uia
        self.held_keys: set[str] = set()
        self.held_buttons: set[str] = set()
        self._last_bg_hwnd: int = 0
        self._user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None
        if self._user32 is not None:
            self._user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
            self._user32.SendInput.restype = wintypes.UINT
            self._user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            self._user32.GetAsyncKeyState.restype = ctypes.c_short
            self._user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            self._user32.PostMessageW.restype = wintypes.BOOL
            self._user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
            self._user32.ScreenToClient.restype = wintypes.BOOL
            self._user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
            self._user32.GetGUIThreadInfo.restype = wintypes.BOOL
            self._user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    def held_names(self) -> list[str]:
        return sorted(self.held_keys | {f"mouse_{b}" for b in self.held_buttons})

    def release_all(self) -> list[str]:
        """Release every held key and mouse button."""
        released: list[str] = []
        if sys.platform != "win32" or self._user32 is None:
            self.held_keys.clear()
            self.held_buttons.clear()
            return released
        inputs: list[_INPUT] = []
        for btn in list(self.held_buttons):
            flag = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}.get(btn)
            if flag:
                inputs.append(_mouse_input(flag))
                released.append(f"mouse_{btn}")
        self.held_buttons.clear()
        for key in list(self.held_keys):
            vk = VK_NAMES.get(key.lower())
            if vk:
                flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
                inputs.append(_key_input(vk=vk, flags=flags))
                released.append(key)
        self.held_keys.clear()
        if inputs:
            self._send_inputs(inputs)
        return released

    def _send_inputs(self, inputs: list[_INPUT]) -> None:
        if not inputs or self._user32 is None:
            return
        arr = (_INPUT * len(inputs))(*inputs)
        sent = int(self._user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT)))
        if sent != len(inputs):
            raise OSError(f"SendInput incomplete ({sent}/{len(inputs)}); target window may be elevated (UIPI)")

    def _user_holds_modifier(self) -> bool:
        if self._user32 is None:
            return False
        held_vks = {VK_NAMES.get(k.lower()) for k in self.held_keys}
        for vk in MODIFIER_VKS:
            if vk in held_vks:
                continue
            if self._user32.GetAsyncKeyState(vk) & 0x8000:
                return True
        return False

    def _frame_to_screen(
        self, x: float, y: float, disp: DisplayRect, frame_size: tuple[int, int]
    ) -> tuple[int, int]:
        fw, fh = max(1, frame_size[0]), max(1, frame_size[1])
        sx = disp.left + int(round(x * disp.width / float(fw)))
        sy = disp.top + int(round(y * disp.height / float(fh)))
        return sx, sy

    def _normalize_abs(self, x: int, y: int) -> tuple[int, int]:
        assert self._user32 is not None
        vx = int(self._user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        vy = int(self._user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        vw = max(2, int(self._user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
        vh = max(2, int(self._user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
        nx = max(0, min(65535, round((x - vx) * 65535 / (vw - 1))))
        ny = max(0, min(65535, round((y - vy) * 65535 / (vh - 1))))
        return nx, ny

    def execute(
        self,
        line: str,
        mode: str,
        frame_size: tuple[int, int],
        display: DisplayRect,
        target: TargetBinding | None,
        element_ref: dict[str, Any] | None = None,
        image_payload: dict[str, Any] | None = None,
        ax_only: bool = False,
        abort_check: Callable[[], bool] | None = None,
        open_handler: Callable[[str, str, TargetBinding | None], tuple[bool, dict[str, Any], str | None]] | None = None,
    ) -> tuple[bool, dict[str, Any], str | None]:
        """Execute one command line. Returns (ok, observed_dict, error_code)."""
        from freefall.commands import Command, parse_line

        elem_map = None
        if element_ref is not None and "n" in element_ref:
            n_val = int(element_ref["n"])
            pair = self.uia.get_element(n_val)
            elem_map = {n_val: pair[0].to_protocol() if pair else {"n": n_val, "role": "element", "x": 0, "y": 0, "w": 1, "h": 1}}

        cmd = parse_line(line, elements=elem_map)
        if not isinstance(cmd, Command):
            return (False, {}, "bad_command")

        # Guide mode never posts input — enforced here at the client edge.
        if mode == "guide" and cmd.verb not in GUIDE_SAFE_VERBS:
            return (False, {}, "guide_mode: Guide never acts")

        if cmd.verb == "wait":
            ms = min(10_000, max(0, int(cmd.args.get("ms", 0))))
            end = time.monotonic() + ms / 1000.0
            while time.monotonic() < end:
                if abort_check and abort_check():
                    return (False, {}, "stopped")
                time.sleep(0.02)
            return (True, {"via": "noop"}, None)

        if cmd.verb in ("say", "done", "note", "task", "inspect", "point_at"):
            return (True, {"via": "overlay" if cmd.verb in ("inspect", "point_at") else "noop"}, None)

        if mode == "dry-run":
            if cmd.verb == "open" and open_handler is not None:
                return open_handler(cmd.args.get("text", ""), mode, target)
            return (True, {"via": "dry-run", "line": line}, None)

        if cmd.verb == "copy":
            if not image_payload or not image_payload.get("png"):
                return (False, {}, "bad_command")
            try:
                _copy_png_to_clipboard(str(image_payload["png"]))
                return (True, {"via": "hid-events"}, None)
            except Exception as exc:
                return (False, {}, f"clipboard_failed: {exc}")

        if cmd.verb == "open":
            if open_handler is None:
                return (False, {}, "open_not_found")
            ok, obs, err = open_handler(cmd.args.get("text", ""), mode, target)
            if ok and obs.get("hwnd"):
                self._last_bg_hwnd = int(obs["hwnd"])
            return (ok, obs, err)

        # Element lines (#N)
        if element_ref is not None and cmd.verb in ("el_press", "el_type", "el_focus"):
            n = int(element_ref["n"])
            action = {"el_press": "press", "el_type": "type", "el_focus": "focus"}[cmd.verb]
            ok, via, err = self.uia.act_element(n, action, text=cmd.args.get("text"), target=target)
            if ok:
                pair = self.uia.get_element(n)
                if pair:
                    self._last_bg_hwnd = pair[0].hwnd
                return (True, {"via": via}, None)
            if ax_only or mode == "background":
                return (False, {"via": via}, err)
            # In Drive mode fallback to element center if allowed
            pair = self.uia.get_element(n)
            if not pair:
                return (False, {}, "stale_target")
            rec = pair[0]
            cx, cy = rec.x + rec.w // 2, rec.y + rec.h // 2
            if action == "press":
                return self._drive_click(cx, cy, "left", 1, frame_size, display, target)
            if action == "type":
                ok_c, _, err_c = self._drive_click(cx, cy, "left", 1, frame_size, display, target)
                if not ok_c:
                    return (False, {}, err_c)
                return self._drive_type(cmd.args.get("text", ""), target, abort_check)

        if mode == "background":
            return self._exec_background(cmd, frame_size, display, target, abort_check)
        if mode == "drive":
            return self._exec_drive(cmd, frame_size, display, target, abort_check)
        return (False, {}, "bad_command")

    # ------------------------------------------------------------------ Background
    def _resolve_bg_hwnd(self, target: TargetBinding | None) -> int | None:
        if target is not None:
            if not verify_binding(target):
                return None
            wins = [w for w in enumerate_windows() if w.pid == target.pid]
            if not wins:
                return None
            return wins[0].hwnd
        if self._last_bg_hwnd:
            return self._last_bg_hwnd
        return None

    def _resolve_bg_focus_child(self, root_hwnd: int) -> int:
        if self._user32 is None:
            return root_hwnd
        tid = int(self._user32.GetWindowThreadProcessId(wintypes.HWND(root_hwnd), None))
        info = _GUITHREADINFO()
        info.cbSize = ctypes.sizeof(_GUITHREADINFO)
        if tid and self._user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
            for cand in (info.hwndFocus, info.hwndCaret, info.hwndActive):
                if cand:
                    return int(cand)
        return root_hwnd

    def _exec_background(
        self,
        cmd: Any,
        frame_size: tuple[int, int],
        display: DisplayRect,
        target: TargetBinding | None,
        abort_check: Callable[[], bool] | None,
    ) -> tuple[bool, dict[str, Any], str | None]:
        assert self._user32 is not None
        if target is not None and not verify_binding(target):
            return (False, {}, "no_target_app")

        if cmd.verb in ("click", "double", "scroll"):
            sx, sy = self._frame_to_screen(cmd.args["x"], cmd.args["y"], display, frame_size)
            hwnd, pid = window_at_point(sx, sy)
            if not hwnd:
                return (False, {}, "no_target_app")
            if target is not None and pid != target.pid:
                return (False, {}, "off_target_window")
            self._last_bg_hwnd = hwnd
            pt = wintypes.POINT(sx, sy)
            self._user32.ScreenToClient(wintypes.HWND(hwnd), ctypes.byref(pt))
            lparam = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
            if cmd.verb == "scroll":
                dy = int(cmd.args.get("dy", 0))
                wparam = ((int(-dy * WHEEL_DELTA) & 0xFFFF) << 16)
                self._user32.PostMessageW(wintypes.HWND(hwnd), WM_MOUSEWHEEL, wparam, ((sy & 0xFFFF) << 16) | (sx & 0xFFFF))
                return (True, {"via": "pid-events"}, None)

            btn = cmd.args.get("button", "left")
            count = 2 if cmd.verb == "double" else int(cmd.args.get("count", 1))
            down_m, up_m, mk = (
                (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON)
                if btn == "right"
                else (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON)
                if btn == "middle"
                else (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON)
            )
            for _ in range(count):
                self._user32.PostMessageW(wintypes.HWND(hwnd), down_m, mk, lparam)
                self._user32.PostMessageW(wintypes.HWND(hwnd), up_m, 0, lparam)
                time.sleep(0.02)
            return (True, {"via": "pid-events"}, None)

        if cmd.verb == "type":
            hwnd = self._resolve_bg_hwnd(target)
            if not hwnd:
                return (False, {}, "no_target_app")
            dest = self._resolve_bg_focus_child(hwnd)
            text = cmd.args.get("text", "")
            for ch in text:
                if abort_check and abort_check():
                    return (False, {}, "stopped")
                self._user32.PostMessageW(wintypes.HWND(dest), WM_CHAR, ord(ch), 0)
                time.sleep(0.008)
            return (True, {"via": "pid-events"}, None)

        if cmd.verb == "press":
            parts = _extract_press_keys(cmd.args)
            if not parts:
                return (False, {}, "bad_command")
            if len(parts) > 1:
                return (False, {}, "background_focus")
            vk = VK_NAMES.get(parts[0])
            if not vk:
                return (False, {}, "bad_command")
            hwnd = self._resolve_bg_hwnd(target)
            if not hwnd:
                return (False, {}, "no_target_app")
            dest = self._resolve_bg_focus_child(hwnd)
            self._user32.PostMessageW(wintypes.HWND(dest), WM_KEYDOWN, vk, 0)
            self._user32.PostMessageW(wintypes.HWND(dest), WM_KEYUP, vk, 0)
            return (True, {"via": "pid-events"}, None)

        return (False, {}, "background_focus")

    # ------------------------------------------------------------------ Drive
    def _verify_drive_target(self, sx: int | None, sy: int | None, target: TargetBinding | None) -> str | None:
        if target is None:
            return None
        if not verify_binding(target):
            return "no_target_app"
        if sx is not None and sy is not None:
            _hwnd, pid = window_at_point(sx, sy)
            if pid != target.pid:
                return "off_target_window"
        else:
            _fg_hwnd, fg_pid, _ = foreground_window_info()
            if fg_pid != target.pid:
                return "off_target_window"
        return None

    def _exec_drive(
        self,
        cmd: Any,
        frame_size: tuple[int, int],
        display: DisplayRect,
        target: TargetBinding | None,
        abort_check: Callable[[], bool] | None,
    ) -> tuple[bool, dict[str, Any], str | None]:
        if self._user_holds_modifier():
            return (False, {}, "user_modifier_held")

        v = cmd.verb
        if v == "move":
            sx, sy = self._frame_to_screen(cmd.args["x"], cmd.args["y"], display, frame_size)
            if err := self._verify_drive_target(sx, sy, target):
                return (False, {}, err)
            nx, ny = self._normalize_abs(sx, sy)
            self._send_inputs([_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)])
            return (True, {"via": "hid-events"}, None)

        if v in ("click", "double"):
            count = 2 if v == "double" else int(cmd.args.get("count", 1))
            return self._drive_click(
                cmd.args["x"],
                cmd.args["y"],
                cmd.args.get("button", "left"),
                count,
                frame_size,
                display,
                target,
            )

        if v == "drag":
            sx1, sy1 = self._frame_to_screen(cmd.args["x1"], cmd.args["y1"], display, frame_size)
            sx2, sy2 = self._frame_to_screen(cmd.args["x2"], cmd.args["y2"], display, frame_size)
            if err := self._verify_drive_target(sx1, sy1, target):
                return (False, {}, err)
            if err := self._verify_drive_target(sx2, sy2, target):
                return (False, {}, err)
            nx1, ny1 = self._normalize_abs(sx1, sy1)
            nx2, ny2 = self._normalize_abs(sx2, sy2)
            self._send_inputs([_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK | MOUSEEVENTF_LEFTDOWN, nx1, ny1)])
            self.held_buttons.add("left")
            steps = 8
            for i in range(1, steps + 1):
                if abort_check and abort_check():
                    self.release_all()
                    return (False, {}, "stopped")
                ix = round(nx1 + (nx2 - nx1) * i / steps)
                iy = round(ny1 + (ny2 - ny1) * i / steps)
                self._send_inputs([_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ix, iy)])
                time.sleep(0.015)
            self._send_inputs([_mouse_input(MOUSEEVENTF_LEFTUP)])
            self.held_buttons.discard("left")
            return (True, {"via": "hid-events"}, None)

        if v == "scroll":
            sx, sy = self._frame_to_screen(cmd.args["x"], cmd.args["y"], display, frame_size)
            if err := self._verify_drive_target(sx, sy, target):
                return (False, {}, err)
            nx, ny = self._normalize_abs(sx, sy)
            inputs = [_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)]
            dy = int(cmd.args.get("dy", 0))
            dx = int(cmd.args.get("dx", 0))
            if dy:
                inputs.append(_mouse_input(MOUSEEVENTF_WHEEL, data=int(-dy * WHEEL_DELTA)))
            if dx:
                inputs.append(_mouse_input(MOUSEEVENTF_HWHEEL, data=int(-dx * WHEEL_DELTA)))
            self._send_inputs(inputs)
            return (True, {"via": "hid-events"}, None)

        if v == "type":
            return self._drive_type(cmd.args.get("text", ""), target, abort_check)

        if v == "press":
            if err := self._verify_drive_target(None, None, target):
                return (False, {}, err)
            parts = _extract_press_keys(cmd.args)
            vks = [VK_NAMES.get(p) for p in parts]
            if not vks or any(k is None for k in vks):
                return (False, {}, "bad_command")
            downs = [_key_input(vk=k, flags=KEYEVENTF_EXTENDEDKEY if k in EXTENDED_VKS else 0) for k in vks if k]
            ups = [_key_input(vk=k, flags=KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if k in EXTENDED_VKS else 0)) for k in reversed(vks) if k]
            self._send_inputs(downs + ups)
            return (True, {"via": "hid-events"}, None)

        if v == "hold":
            if target and (err := self._verify_drive_target(None, None, target)):
                return (False, {}, err)
            if "button" in cmd.args:
                btn = cmd.args["button"]
                flag = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}.get(btn)
                if not flag:
                    return (False, {}, "bad_command")
                self._send_inputs([_mouse_input(flag)])
                self.held_buttons.add(btn)
                return (True, {"via": "hid-events"}, None)
            key = str(cmd.args.get("key", "")).lower()
            vk = VK_NAMES.get(key)
            if not vk:
                return (False, {}, "bad_command")
            self._send_inputs([_key_input(vk=vk, flags=KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)])
            self.held_keys.add(key)
            return (True, {"via": "hid-events"}, None)

        if v == "release":
            if "button" in cmd.args:
                btn = cmd.args["button"]
                flag = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}.get(btn)
                if flag:
                    self._send_inputs([_mouse_input(flag)])
                    self.held_buttons.discard(btn)
                return (True, {"via": "hid-events"}, None)
            key = str(cmd.args.get("key", "")).lower()
            if key == "all":
                self.release_all()
                return (True, {"via": "hid-events"}, None)
            vk = VK_NAMES.get(key)
            if vk:
                self._send_inputs([_key_input(vk=vk, flags=KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0))])
                self.held_keys.discard(key)
            return (True, {"via": "hid-events"}, None)

        return (False, {}, "bad_command")

    def _drive_click(
        self,
        fx: float,
        fy: float,
        button: str,
        count: int,
        frame_size: tuple[int, int],
        display: DisplayRect,
        target: TargetBinding | None,
    ) -> tuple[bool, dict[str, Any], str | None]:
        sx, sy = self._frame_to_screen(fx, fy, display, frame_size)
        if err := self._verify_drive_target(sx, sy, target):
            return (False, {}, err)
        nx, ny = self._normalize_abs(sx, sy)
        down_f, up_f = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }.get(button, (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
        inputs: list[_INPUT] = [_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)]
        for _ in range(max(1, count)):
            inputs.append(_mouse_input(down_f))
            inputs.append(_mouse_input(up_f))
        self._send_inputs(inputs)
        return (True, {"via": "hid-events"}, None)

    def _drive_type(
        self,
        text: str,
        target: TargetBinding | None,
        abort_check: Callable[[], bool] | None,
    ) -> tuple[bool, dict[str, Any], str | None]:
        if err := self._verify_drive_target(None, None, target):
            return (False, {}, err)
        # Pacing matches Freefall's Windows typing fix (#939): 15 ms per char, scaled down for >800 chars.
        delay = 0.015 if len(text) <= 800 else min(0.015, 12.0 / max(1, len(text)))
        for idx, ch in enumerate(text):
            if idx > 0:
                if abort_check and abort_check():
                    self.release_all()
                    return (False, {}, "stopped")
                if self._user_holds_modifier():
                    self.release_all()
                    return (False, {}, "user_modifier_held")
                if err := self._verify_drive_target(None, None, target):
                    self.release_all()
                    return (False, {}, err)
            if ch == "\n":
                self._send_inputs([_key_input(vk=0x0D), _key_input(vk=0x0D, flags=KEYEVENTF_KEYUP)])
            else:
                code = ord(ch)
                self._send_inputs([
                    _key_input(scan=code, flags=KEYEVENTF_UNICODE),
                    _key_input(scan=code, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
                ])
            time.sleep(delay)
        return (True, {"via": "hid-events"}, None)
