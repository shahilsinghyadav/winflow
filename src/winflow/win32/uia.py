"""Windows UI Automation (IUIAutomation) reader, password-field shield, and background action executor."""

from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass
from typing import Any

from .windows import TargetBinding, enumerate_windows, foreground_window_info, verify_binding

# UIA ControlType IDs -> Freefall-style roles
CONTROL_TYPE_ROLES: dict[int, str] = {
    50000: "button",
    50001: "calendar",
    50002: "checkbox",
    50003: "combobox",
    50004: "textfield",
    50005: "link",
    50006: "image",
    50007: "listitem",
    50008: "list",
    50009: "menu",
    50010: "menubar",
    50011: "menuitem",
    50012: "progressbar",
    50013: "radiobutton",
    50014: "scrollbar",
    50015: "slider",
    50016: "spinner",
    50017: "statusbar",
    50018: "tab",
    50019: "tabitem",
    50020: "statictext",
    50021: "toolbar",
    50022: "tooltip",
    50023: "tree",
    50024: "treeitem",
    50025: "custom",
    50026: "group",
    50027: "thumb",
    50028: "datagrid",
    50029: "dataitem",
    50030: "document",
    50031: "splitbutton",
    50032: "window",
    50033: "pane",
    50034: "header",
    50035: "headeritem",
    50036: "table",
    50037: "titlebar",
    50038: "separator",
}

ACTIONABLE_ROLES = frozenset(
    {
        "button",
        "checkbox",
        "combobox",
        "textfield",
        "link",
        "listitem",
        "menuitem",
        "radiobutton",
        "slider",
        "spinner",
        "tabitem",
        "treeitem",
        "splitbutton",
        "document",
    }
)

UIA_InvokePatternId = 10000
UIA_SelectionItemPatternId = 10010
UIA_ValuePatternId = 10002
UIA_ExpandCollapsePatternId = 10005
UIA_TogglePatternId = 10015

MAX_ELEMENTS = 150
MAX_DEPTH = 14


@dataclass
class UIAElementRecord:
    n: int
    role: str
    title: str
    automation_id: str
    value: str | None
    enabled: bool
    x: int
    y: int
    w: int
    h: int
    runtime_id: tuple[int, ...]
    hwnd: int
    is_password: bool = False

    def to_protocol(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "n": self.n,
            "role": self.role,
            "x": self.x,
            "y": self.y,
            "w": self.w,
            "h": self.h,
            "enabled": self.enabled,
        }
        if self.title:
            out["title"] = self.title[:120]
        if self.automation_id:
            out["id"] = self.automation_id[:80]
        if self.value is not None and not self.is_password:
            out["value"] = self.value[:200]
        return out


class UIAClient:
    """Thread-safe wrapper around Microsoft UIAutomationClient COM interface."""

    def __init__(self) -> None:
        self._uia = None
        self._table_counter = 0
        self._last_table_id = "t0"
        self._last_elements: dict[int, tuple[UIAElementRecord, Any]] = {}
        self._last_password_rects: list[tuple[int, int, int, int]] = []
        self._last_digest: str = ""

    def _ensure_uia(self):
        if sys.platform != "win32":
            return None
        if self._uia is not None:
            return self._uia
        import comtypes
        import comtypes.client

        try:
            ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        except Exception:
            try:
                comtypes.CoInitialize()
            except Exception:
                pass
        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        self._uia_mod = uia_mod
        self._uia = comtypes.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}",
            interface=uia_mod.IUIAutomation,
        )
        return self._uia

    @property
    def password_rects(self) -> list[tuple[int, int, int, int]]:
        return list(self._last_password_rects)

    def read_focused(self, target: TargetBinding | None, after_cmd: str | None = None) -> dict[str, Any] | None:
        """Read focused element role/title for client.state.ax_focus (never value)."""
        if sys.platform != "win32":
            return None
        try:
            uia = self._ensure_uia()
            if uia is None:
                return None
            el = uia.GetFocusedElement()
            if el is None:
                return None
            if target is not None:
                if not verify_binding(target):
                    return None
                if int(el.CurrentProcessId) != target.pid:
                    return None
            if bool(el.CurrentIsPassword):
                return {"role": "textfield", "title": "Password field", **({"after_cmd": after_cmd} if after_cmd else {})}
            ct = int(el.CurrentControlType)
            role = CONTROL_TYPE_ROLES.get(ct, "element")
            title = (el.CurrentName or "").strip()[:120]
            res: dict[str, Any] = {"role": role, "title": title}
            if after_cmd:
                res["after_cmd"] = after_cmd
            return res
        except Exception:
            return None

    def read_elements(
        self,
        target: TargetBinding | None,
        frame_origin: tuple[int, int] = (0, 0),
        frame_size: tuple[int, int] = (1920, 1080),
        display_size: tuple[int, int] = (1920, 1080),
    ) -> tuple[str, list[dict[str, Any]], bool, bool]:
        """Walk UIA tree on bound target (or foreground window) and return (table_id, elements, truncated, unchanged)."""
        if sys.platform != "win32":
            return ("t0", [], False, True)
        uia = self._ensure_uia()
        if uia is None:
            return ("t0", [], False, True)

        if target is not None:
            if not verify_binding(target):
                return (self._last_table_id, [], False, False)
            wins = [w for w in enumerate_windows() if w.pid == target.pid]
        else:
            hwnd, pid, _exe = foreground_window_info()
            wins = [w for w in enumerate_windows() if w.hwnd == hwnd] if hwnd else []

        if not wins:
            return (self._last_table_id, [], False, True)

        walker = uia.ControlViewWalker
        ox, oy = frame_origin
        dw, dh = max(1, display_size[0]), max(1, display_size[1])
        fw, fh = max(1, frame_size[0]), max(1, frame_size[1])
        sx = fw / float(dw)
        sy = fh / float(dh)

        records: list[tuple[UIAElementRecord, Any]] = []
        pw_rects: list[tuple[int, int, int, int]] = []
        truncated = False
        deadline = time.monotonic() + 0.45

        def _walk(node, hwnd_root: int, depth: int) -> None:
            nonlocal truncated
            if time.monotonic() > deadline or len(records) >= MAX_ELEMENTS or depth > MAX_DEPTH:
                if len(records) >= MAX_ELEMENTS:
                    truncated = True
                return
            try:
                is_pw = bool(node.CurrentIsPassword)
                rect = node.CurrentBoundingRectangle
                rx = int(rect.left)
                ry = int(rect.top)
                rw = int(rect.right - rect.left)
                rh = int(rect.bottom - rect.top)
                if is_pw:
                    if rw > 0 and rh > 0:
                        pw_rects.append((rx, ry, rw, rh))
                    # Never list password field or anything under it.
                    return

                ct = int(node.CurrentControlType)
                role = CONTROL_TYPE_ROLES.get(ct, "element")
                name = (node.CurrentName or "").strip()
                aid = (node.CurrentAutomationId or "").strip()
                enabled = bool(node.CurrentIsEnabled)
                offscreen = bool(node.CurrentIsOffscreen)

                if not offscreen and rw >= 4 and rh >= 4 and (role in ACTIONABLE_ROLES or name):
                    fx = int(round((rx - ox) * sx))
                    fy = int(round((ry - oy) * sy))
                    f_w = max(1, int(round(rw * sx)))
                    f_h = max(1, int(round(rh * sy)))
                    val: str | None = None
                    if role in ("textfield", "combobox", "document"):
                        try:
                            vp = node.GetCurrentPattern(UIA_ValuePatternId)
                            if vp is not None:
                                vp_typed = vp.QueryInterface(self._uia_mod.IUIAutomationValuePattern)
                                raw_v = vp_typed.CurrentValue
                                if isinstance(raw_v, str):
                                    val = raw_v[:200]
                        except Exception:
                            pass
                    try:
                        rid = tuple(int(x) for x in node.GetRuntimeId())
                    except Exception:
                        rid = ()
                    n = len(records) + 1
                    rec = UIAElementRecord(
                        n=n,
                        role=role,
                        title=name,
                        automation_id=aid,
                        value=val,
                        enabled=enabled,
                        x=fx,
                        y=fy,
                        w=f_w,
                        h=f_h,
                        runtime_id=rid,
                        hwnd=hwnd_root,
                        is_password=False,
                    )
                    records.append((rec, node))

                child = walker.GetFirstChildElement(node)
                while child is not None:
                    if len(records) >= MAX_ELEMENTS or time.monotonic() > deadline:
                        if len(records) >= MAX_ELEMENTS:
                            truncated = True
                        break
                    _walk(child, hwnd_root, depth + 1)
                    child = walker.GetNextSiblingElement(child)
            except Exception:
                return

        for w in wins[:3]:
            try:
                root = uia.ElementFromHandle(w.hwnd)
                if root is not None:
                    _walk(root, w.hwnd, 0)
            except Exception:
                continue

        self._last_password_rects = pw_rects
        digest = "|".join(f"{r.n}:{r.role}:{r.title}:{r.x},{r.y},{r.w},{r.h}:{r.value}" for r, _ in records)
        unchanged = digest == self._last_digest and bool(records)
        if not unchanged:
            self._table_counter += 1
            self._last_table_id = f"t{self._table_counter}"
            self._last_digest = digest
        self._last_elements = {r.n: (r, el) for r, el in records}
        return (self._last_table_id, [r.to_protocol() for r, _ in records], truncated, unchanged)

    def get_element(self, n: int) -> tuple[UIAElementRecord, Any] | None:
        return self._last_elements.get(n)

    def act_element(
        self,
        n: int,
        action: str,
        text: str | None = None,
        target: TargetBinding | None = None,
    ) -> tuple[bool, str, str | None]:
        """Execute background UIA action (press, focus, type) on element #n.
        Returns (ok, observed_via, error_code).
        """
        pair = self._last_elements.get(n)
        if pair is None:
            return (False, "ax-press", "stale_target")
        rec, node = pair
        try:
            if target is not None:
                if not verify_binding(target) or int(node.CurrentProcessId) != target.pid:
                    return (False, "ax-press", "off_target_element")
            if bool(node.CurrentIsPassword):
                return (False, "ax-press", "off_target_element")
            if not bool(node.CurrentIsEnabled):
                return (False, "ax-press", "element_disabled")

            if action == "focus":
                node.SetFocus()
                return (True, "ax-focus", None)

            if action == "type":
                val = text or ""
                try:
                    vp = node.GetCurrentPattern(UIA_ValuePatternId)
                    if vp is not None:
                        vp_typed = vp.QueryInterface(self._uia_mod.IUIAutomationValuePattern)
                        if not bool(vp_typed.CurrentIsReadOnly):
                            vp_typed.SetValue(val)
                            return (True, "ax-value", None)
                except Exception:
                    pass
                # Fallback: focus element and post WM_CHAR if same hwnd
                try:
                    node.SetFocus()
                except Exception:
                    pass
                return (False, "ax-value", "ax_focus_failed")

            if action == "press":
                for pid, iface_name, method in (
                    (UIA_InvokePatternId, "IUIAutomationInvokePattern", "Invoke"),
                    (UIA_TogglePatternId, "IUIAutomationTogglePattern", "Toggle"),
                    (UIA_SelectionItemPatternId, "IUIAutomationSelectionItemPattern", "Select"),
                    (UIA_ExpandCollapsePatternId, "IUIAutomationExpandCollapsePattern", "Expand"),
                ):
                    try:
                        pat = node.GetCurrentPattern(pid)
                        if pat is not None:
                            typed = pat.QueryInterface(getattr(self._uia_mod, iface_name))
                            getattr(typed, method)()
                            return (True, "ax-press", None)
                    except Exception:
                        continue
                # No pattern available
                return (False, "ax-press", "background_focus")
        except Exception:
            return (False, "ax-press", "stale_target")
        return (False, "ax-press", "bad_command")
