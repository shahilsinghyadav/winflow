"""Screen and Private-mode per-window capture with change gating and excluded-app masking."""

from __future__ import annotations

import ctypes
import hashlib
import io
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass

import mss
from PIL import Image, ImageDraw

from .dpi import DisplayRect, ensure_dpi_aware, enumerate_displays
from .windows import TargetBinding, WindowInfo, enumerate_windows, verify_binding

PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0
MAX_FRAME_WIDTH = 1280


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


@dataclass
class CapturedFrame:
    seq: int
    jpeg: bytes
    width: int
    height: int
    display: int
    scale: float
    captured_ts: float
    windows: int
    owner_pid: int | None = None
    region: tuple[float, float, float, float] | None = None


def _capture_hwnd_image(hwnd: int, w: int, h: int) -> Image.Image | None:
    """Capture a single top-level window using PrintWindow(PW_RENDERFULLCONTENT)."""
    if sys.platform != "win32" or w <= 0 or h <= 0:
        return None
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int

    hdc_win = user32.GetWindowDC(wintypes.HWND(hwnd))
    if not hdc_win:
        return None
    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
        if not hdc_mem:
            return None
        hbmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
        if not hbmp:
            return None
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        ok = user32.PrintWindow(wintypes.HWND(hwnd), hdc_mem, PW_RENDERFULLCONTENT)
        if not ok:
            ok = user32.PrintWindow(wintypes.HWND(hwnd), hdc_mem, 0)
        if not ok:
            return None

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        rows = gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if rows == 0:
            return None
        return Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1).convert("RGB")
    finally:
        if old_obj and hdc_mem:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(wintypes.HWND(hwnd), hdc_win)


def pick_private_display(binding: TargetBinding, displays: list[DisplayRect], windows: list[WindowInfo]) -> DisplayRect:
    """Pick the display showing the largest area of the target's topmost visible window."""
    if not displays:
        return DisplayRect(id=1, left=0, top=0, width=1920, height=1080, scale=1.0, primary=True)
    target_wins = [w for w in windows if w.pid == binding.pid and w.width > 0 and w.height > 0]
    if not target_wins:
        return displays[0]
    w0 = target_wins[0]
    best = displays[0]
    best_area = -1
    for d in displays:
        ix = max(0, min(w0.right, d.left + d.width) - max(w0.left, d.left))
        iy = max(0, min(w0.bottom, d.top + d.height) - max(w0.top, d.top))
        area = ix * iy
        if area > best_area:
            best_area = area
            best = d
    return best


class ScreenCapturer:
    """Captures full screen or Private-mode target windows as downscaled JPEGs."""

    def __init__(
        self,
        display_id: int = 1,
        target: TargetBinding | None = None,
        excluded_apps: list[str] | None = None,
    ) -> None:
        ensure_dpi_aware()
        self.display_id = display_id
        self.target = target
        self.excluded_apps = {a.strip().lower() for a in (excluded_apps or []) if a.strip()}
        self._seq = 0
        self._last_digest: bytes | None = None
        self._last_sent_at: float = 0.0
        self._binding_dead = False

    def capture(self, force: bool = False, start_monotonic: float = 0.0) -> CapturedFrame | None:
        if self._binding_dead:
            return None
        displays = enumerate_displays()
        disp = next((d for d in displays if d.id == self.display_id), displays[0])
        captured_t = max(0.0, time.monotonic() - start_monotonic) if start_monotonic else time.monotonic()

        if self.target is not None:
            if not verify_binding(self.target):
                self._binding_dead = True
                return None
            img, win_count = self._capture_private(disp, self.target)
            if img is None:
                return None
        else:
            img, win_count = self._capture_fullscreen(disp)
            if img is None:
                return None

        # Downscale if wider than MAX_FRAME_WIDTH while preserving aspect ratio.
        orig_w, orig_h = img.size
        scale = float(disp.scale)
        if orig_w > MAX_FRAME_WIDTH:
            ratio = MAX_FRAME_WIDTH / float(orig_w)
            new_h = max(1, int(round(orig_h * ratio)))
            img = img.resize((MAX_FRAME_WIDTH, new_h), Image.Resampling.BILINEAR)

        # Change-gating via 64x36 grayscale digest unless forced or >3s heartbeat.
        thumb = img.resize((64, 36), Image.Resampling.BILINEAR).convert("L").tobytes()
        digest = hashlib.blake2b(thumb, digest_size=16).digest()
        now = time.monotonic()
        if not force and digest == self._last_digest and (now - self._last_sent_at) < 3.0:
            return None
        self._last_digest = digest
        self._last_sent_at = now

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=72, optimize=False)
        self._seq += 1
        return CapturedFrame(
            seq=self._seq,
            jpeg=buf.getvalue(),
            width=img.width,
            height=img.height,
            display=disp.id,
            scale=scale,
            captured_ts=captured_t,
            windows=win_count,
            owner_pid=self.target.pid if self.target else None,
            region=(float(disp.left), float(disp.top), float(disp.width), float(disp.height)),
        )

    def _capture_fullscreen(self, disp: DisplayRect) -> tuple[Image.Image | None, int]:
        mon = {"left": disp.left, "top": disp.top, "width": disp.width, "height": disp.height}
        with mss.MSS() as sct:
            shot = sct.grab(mon)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

        wins = enumerate_windows()
        if self.excluded_apps:
            draw = ImageDraw.Draw(img)
            for w in wins:
                if w.exe_name.lower() in self.excluded_apps:
                    x1 = max(0, w.left - disp.left)
                    y1 = max(0, w.top - disp.top)
                    x2 = min(disp.width, w.right - disp.left)
                    y2 = min(disp.height, w.bottom - disp.top)
                    if x2 > x1 and y2 > y1:
                        draw.rectangle([x1, y1, x2, y2], fill=(0, 0, 0))
        return img, len(wins)

    def _capture_private(self, disp: DisplayRect, target: TargetBinding) -> tuple[Image.Image | None, int]:
        wins = [w for w in enumerate_windows() if w.pid == target.pid]
        if not wins:
            return None, 0
        canvas = Image.new("RGB", (disp.width, disp.height), (0, 0, 0))
        composited = 0
        # Draw bottom-to-top so topmost window wins overlap.
        for w in reversed(wins):
            ix1 = max(w.left, disp.left)
            iy1 = max(w.top, disp.top)
            ix2 = min(w.right, disp.left + disp.width)
            iy2 = min(w.bottom, disp.top + disp.height)
            if ix2 <= ix1 or iy2 <= iy1:
                continue
            win_img = _capture_hwnd_image(w.hwnd, w.width, w.height)
            if win_img is None:
                continue
            crop_box = (ix1 - w.left, iy1 - w.top, ix2 - w.left, iy2 - w.top)
            cropped = win_img.crop(crop_box)
            canvas.paste(cropped, (ix1 - disp.left, iy1 - disp.top))
            composited += 1
        if composited == 0:
            return None, 0
        return canvas, composited
