"""Windows `open "..."` target resolver: Win32 apps, Start Menu shortcuts, UWP apps, Explorer folders, URLs, and mailto drafts."""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from ctypes import wintypes
from pathlib import Path
from typing import Any

from .windows import TargetBinding, enumerate_windows, process_image_name

_DOMAIN_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s]*)?$")

KNOWN_FOLDERS: dict[str, Path] = {
    "downloads": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "desktop": Path.home() / "Desktop",
    "pictures": Path.home() / "Pictures",
    "music": Path.home() / "Music",
    "videos": Path.home() / "Videos",
    "home": Path.home(),
}


def _bring_or_open_hwnd(hwnd: int, mode: str) -> None:
    if sys.platform != "win32" or not hwnd or mode != "drive":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    target = wintypes.HWND(hwnd)
    user32.ShowWindow(target, 9)  # SW_RESTORE
    fg = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(fg_tid, cur_tid, True))
    try:
        user32.BringWindowToTop(target)
        user32.SetForegroundWindow(target)
    finally:
        if attached:
            user32.AttachThreadInput(fg_tid, cur_tid, False)


def _search_start_menu(needle: str) -> Path | None:
    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
    ]
    nl = needle.lower()
    exact: Path | None = None
    partial: Path | None = None
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*.lnk"):
            stem = p.stem.lower()
            if stem == nl:
                exact = p
                break
            if nl in stem and partial is None:
                partial = p
        if exact:
            break
    return exact or partial


def _find_uwp_aumid(needle: str) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        ps = (
            "Get-StartApps | Where-Object { $_.Name -like '*"
            + needle.replace("'", "''")
            + "*' } | Select-Object -First 1 -ExpandProperty AppID"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=2.5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        appid = res.stdout.strip()
        return appid or None
    except Exception:
        return None


def open_target(
    raw_target: str,
    mode: str,
    bound_target: TargetBinding | None = None,
) -> tuple[bool, dict[str, Any], str | None]:
    """Resolve and open an app, folder, URL, or mailto draft respecting mode and Private mode."""
    target = raw_target.strip()
    if not target:
        return (False, {}, "open_not_found")

    lower = target.lower()

    # 1. URLs & mailto
    is_mailto = lower.startswith("mailto:")
    is_url = lower.startswith("https://") or lower.startswith("http://") or bool(_DOMAIN_RE.match(target))
    if is_mailto:
        if bound_target is not None:
            return (False, {}, "off_target_app")
        parsed = urllib.parse.urlparse(target)
        qs = urllib.parse.parse_qs(parsed.query)
        unsupported = set(qs.keys()) - {"subject", "body"}
        if unsupported:
            return (False, {}, "bad_command")
        if mode == "dry-run":
            return (True, {"via": "dry-run", "opened_app": "mailto"}, None)
        os.startfile(target)  # type: ignore[attr-defined]
        return (True, {"via": "hid-events" if mode == "drive" else "pid-events", "opened_app": "Mail"}, None)

    if is_url:
        if bound_target is not None:
            return (False, {}, "off_target_app")
        url = target if lower.startswith(("http://", "https://")) else f"https://{target}"
        if mode == "dry-run":
            return (True, {"via": "dry-run", "opened_app": url}, None)
        os.startfile(url)  # type: ignore[attr-defined]
        return (True, {"via": "hid-events" if mode == "drive" else "pid-events", "opened_app": url}, None)

    # 2. Known folders or explicit local directory
    folder = KNOWN_FOLDERS.get(lower)
    if folder is None and (":" in target or "\\" in target or "/" in target):
        cand = Path(os.path.expandvars(target)).expanduser()
        if cand.exists() and cand.is_dir():
            folder = cand
    if folder is not None and folder.exists():
        if bound_target is not None:
            return (False, {}, "off_target_app")
        if mode == "dry-run":
            return (True, {"via": "dry-run", "opened_app": str(folder)}, None)
        subprocess.Popen(["explorer.exe", str(folder)])
        return (True, {"via": "hid-events" if mode == "drive" else "pid-events", "opened_app": folder.name}, None)

    # 3. Private mode check: only allow opening/focusing the bound app itself
    if bound_target is not None:
        bound_exe = (bound_target.exe_name or process_image_name(bound_target.pid)).lower()
        clean = lower[:-4] if lower.endswith(".exe") else lower
        if clean != bound_exe and clean not in bound_exe:
            return (False, {}, "off_target_app")
        wins = [w for w in enumerate_windows() if w.pid == bound_target.pid]
        if wins:
            if mode == "drive":
                _bring_or_open_hwnd(wins[0].hwnd, mode)
            return (
                True,
                {"via": "dry-run" if mode == "dry-run" else "pid-events", "opened_app": bound_target.exe_name, "hwnd": wins[0].hwnd},
                None,
            )

    # 4. Already running window match
    clean_name = lower[:-4] if lower.endswith(".exe") else lower
    for w in enumerate_windows():
        if w.exe_name.lower() == clean_name or clean_name in w.title.lower():
            if mode == "drive":
                _bring_or_open_hwnd(w.hwnd, mode)
            return (
                True,
                {"via": "dry-run" if mode == "dry-run" else "pid-events", "opened_app": w.exe_name, "hwnd": w.hwnd},
                None,
            )

    # 5. Start Menu .lnk shortcut, PATH executable, or UWP AppID
    lnk = _search_start_menu(target)
    if lnk is not None:
        if mode == "dry-run":
            return (True, {"via": "dry-run", "opened_app": lnk.stem}, None)
        if mode == "background":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 4  # SW_SHOWNOACTIVATE
            subprocess.Popen(["cmd", "/c", "start", "", str(lnk)], startupinfo=si, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.startfile(str(lnk))  # type: ignore[attr-defined]
        return (True, {"via": "hid-events" if mode == "drive" else "pid-events", "opened_app": lnk.stem}, None)

    exe_path = shutil.which(target if lower.endswith(".exe") else f"{target}.exe") or shutil.which(target)
    if exe_path:
        if mode == "dry-run":
            return (True, {"via": "dry-run", "opened_app": Path(exe_path).stem}, None)
        si = subprocess.STARTUPINFO()
        if mode == "background":
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 4
        subprocess.Popen([exe_path], startupinfo=si)
        return (True, {"via": "hid-events" if mode == "drive" else "pid-events", "opened_app": Path(exe_path).stem}, None)

    aumid = _find_uwp_aumid(target)
    if aumid:
        if mode == "dry-run":
            return (True, {"via": "dry-run", "opened_app": target}, None)
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{aumid}"])
        return (True, {"via": "hid-events" if mode == "drive" else "pid-events", "opened_app": target}, None)

    return (False, {}, "open_not_found")
