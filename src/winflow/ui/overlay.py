"""Multi-monitor transparent click-through overlay: Siri-style Purple-Blue-Pink gradient layover, 7-state Companion, Drawing/Guide canvas, Answer Card, and Confirmation Pill."""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QCursor,
    QFont,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..win32.dpi import enumerate_displays
from ..win32.windows import set_overlay_flags
from .theme import Palette, resolve_draw_color

MAX_DRAWINGS = 24
MAX_KEPT = 8
DEFAULT_TTL_S = 6.0


@dataclass
class DrawItem:
    id: str
    verb: str
    args: dict[str, Any]
    color: QColor
    width: float
    keep: bool
    created_at: float
    expires_at: float | None
    name: str | None = None
    screen_rect: tuple[float, float, float, float] | None = None


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


def _aurora_gradient(x1: float, y1: float, x2: float, y2: float, phase: float = 0.0, alpha: float = 1.0) -> QLinearGradient:
    """Purple -> Blue -> Pink animated gradient."""
    g = QLinearGradient(QPointF(x1, y1), QPointF(x2, y2))
    shift = (math.sin(phase) + 1.0) * 0.12
    c_purple = QColor(Palette.PURPLE_BRIGHT)
    c_blue = QColor(Palette.BLUE)
    c_pink = QColor(Palette.PINK)
    for c in (c_purple, c_blue, c_pink):
        c.setAlphaF(max(0.0, min(1.0, alpha)))
    g.setColorAt(0.0, c_purple)
    g.setColorAt(max(0.18, min(0.82, 0.45 + shift - 0.12)), c_blue)
    g.setColorAt(1.0, c_pink)
    return g


class ConfirmationPillWindow(QWidget):
    """Floating non-activating pill with countdown, Cancel, and Now buttons."""

    responded = Signal(str, bool)

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._confirm_id = ""
        self._remaining = 10.0
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(10)

        self._box = QWidget(self)
        self._box.setStyleSheet(
            f"background-color: rgba(16, 18, 28, 245); border: 1.5px solid {Palette.HOLD}; border-radius: 18px;"
        )
        inner = QHBoxLayout(self._box)
        inner.setContentsMargins(14, 8, 12, 8)
        inner.setSpacing(10)

        self._label = QLabel("Confirm action?")
        self._label.setStyleSheet(f"color: {Palette.INK}; font-weight: 600; background: transparent; border: none;")
        self._label.setMaximumWidth(360)
        self._label.setWordWrap(True)
        inner.addWidget(self._label)

        self._cancel_btn = QPushButton("Cancel (Esc)")
        self._cancel_btn.setStyleSheet(
            f"background-color: {Palette.SURFACE_ELEVATED}; color: {Palette.INK}; border: 1px solid {Palette.BORDER}; border-radius: 10px; padding: 5px 10px;"
        )
        self._cancel_btn.clicked.connect(lambda: self._finish(False))
        inner.addWidget(self._cancel_btn)

        self._now_btn = QPushButton("Now (10s)")
        self._now_btn.setStyleSheet(
            f"background-color: {Palette.HOLD}; color: #1A1204; border: none; border-radius: 10px; padding: 5px 12px; font-weight: 700;"
        )
        self._now_btn.clicked.connect(lambda: self._finish(True))
        inner.addWidget(self._now_btn)

        layout.addWidget(self._box)

    def show_request(self, confirm_id: str, summary: str, countdown_s: float, pos: tuple[int, int] | None = None) -> None:
        self._confirm_id = confirm_id
        self._remaining = max(1.0, float(countdown_s))
        self._label.setText(summary)
        self._now_btn.setText(f"Now ({int(math.ceil(self._remaining))}s)")
        self.adjustSize()

        if pos is None:
            screen = QGuiApplication.primaryScreen()
            geo = screen.availableGeometry() if screen else QRectF(0, 0, 1920, 1080).toRect()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + geo.height() - self.height() - 60
        else:
            screen = QGuiApplication.screenAt(QPoint(pos[0], pos[1])) or QGuiApplication.primaryScreen()
            geo = screen.availableGeometry() if screen else QRectF(0, 0, 1920, 1080).toRect()
            x = max(geo.x() + 16, min(pos[0] - self.width() // 2, geo.x() + geo.width() - self.width() - 16))
            y = pos[1] + 34
            if y + self.height() > geo.y() + geo.height() - 16:
                y = pos[1] - self.height() - 28
            y = max(geo.y() + 16, min(y, geo.y() + geo.height() - self.height() - 16))
        self.move(x, y)
        self.show()
        self.raise_()
        set_overlay_flags(int(self.winId()), click_through=False, exclude_from_capture=True)
        self._timer.start()

    def dismiss(self) -> None:
        self._timer.stop()
        self._confirm_id = ""
        self.hide()

    def _tick(self) -> None:
        self._remaining -= 0.1
        if self._remaining <= 0:
            self._finish(False)
            return
        self._now_btn.setText(f"Now ({int(math.ceil(self._remaining))}s)")

    def _finish(self, approved: bool) -> None:
        cid = self._confirm_id
        self.dismiss()
        if cid:
            self.responded.emit(cid, approved)


class AnswerCardWindow(QWidget):
    """Floating written answer card on screen with Copy, Insert, and Close buttons."""

    insert_requested = Signal(str)
    closed_by_user = Signal(str)

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._raw_text = ""
        self._item_id = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        card = QWidget(self)
        card.setStyleSheet(
            f"background-color: rgba(15, 18, 28, 244); border: 1.5px solid {Palette.PURPLE_BRIGHT}; border-radius: 14px;"
        )
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)

        hdr = QHBoxLayout()
        title = QLabel("Winflow Answer")
        title.setStyleSheet(f"color: {Palette.PINK}; font-weight: 700; background: transparent; border: none;")
        hdr.addWidget(title)
        hdr.addStretch()
        close_btn = QPushButton("×")
        close_btn.setFixedSize(24, 24)
        close_btn.setStyleSheet(
            f"background: transparent; color: {Palette.INK2}; border: none; font-size: 16px; font-weight: 700;"
        )
        close_btn.clicked.connect(self._close)
        hdr.addWidget(close_btn)
        v.addLayout(hdr)

        self._browser = QTextBrowser()
        self._browser.setOpenExternalLinks(False)
        self._browser.setStyleSheet(
            f"background-color: rgba(9, 11, 17, 190); color: {Palette.INK}; border: 1px solid {Palette.BORDER}; border-radius: 8px; padding: 8px;"
        )
        self._browser.setMinimumSize(340, 120)
        self._browser.setMaximumSize(480, 320)
        v.addWidget(self._browser)

        btns = QHBoxLayout()
        btns.addStretch()
        copy_btn = QPushButton("Copy")
        copy_btn.setStyleSheet(
            f"background-color: {Palette.SURFACE_ELEVATED}; color: {Palette.INK}; border: 1px solid {Palette.BORDER}; border-radius: 7px; padding: 5px 12px;"
        )
        copy_btn.clicked.connect(self._copy)
        btns.addWidget(copy_btn)

        ins_btn = QPushButton("Insert")
        ins_btn.setStyleSheet(
            f"background: {Palette.GRADIENT_CSS}; color: #FFFFFF; border: none; border-radius: 7px; padding: 5px 12px; font-weight: 600;"
        )
        ins_btn.clicked.connect(lambda: self.insert_requested.emit(self._raw_text))
        btns.addWidget(ins_btn)
        v.addLayout(btns)

        root.addWidget(card)

    def show_answer(self, item_id: str, markdown_text: str, screen_xy: tuple[int, int] | None = None) -> None:
        self._item_id = item_id
        self._raw_text = markdown_text
        self._browser.setMarkdown(markdown_text)
        self.adjustSize()
        if screen_xy is None:
            scr = QGuiApplication.primaryScreen()
            geo = scr.availableGeometry() if scr else QRectF(0, 0, 1920, 1080).toRect()
            x = geo.x() + geo.width() - self.width() - 32
            y = geo.y() + 64
        else:
            x = max(24, screen_xy[0])
            y = max(24, screen_xy[1])
        self.move(x, y)
        self.show()
        set_overlay_flags(int(self.winId()), click_through=False, exclude_from_capture=True)

    def _copy(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(self._raw_text)

    def _close(self) -> None:
        iid = self._item_id
        self.hide()
        if iid:
            self.closed_by_user.emit(iid)


class OverlayScreenCanvas(QWidget):
    """Full-screen transparent click-through canvas for one physical display."""

    def __init__(self, display_rect: tuple[int, int, int, int], controller: "OverlayController", primary: bool = False) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self.ox, self.oy, self.ow, self.oh = display_rect
        self.primary = primary
        self.ctrl = controller
        self.setGeometry(self.ox, self.oy, self.ow, self.oh)

    def apply_flags(self, exclude_from_capture: bool) -> None:
        set_overlay_flags(int(self.winId()), click_through=True, exclude_from_capture=exclude_from_capture)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        now = time.monotonic()

        # 1. Siri-style glowing screen-edge aurora & bottom waveform layover when listening or responding
        if self.ctrl.siri_alpha > 0.01:
            self._paint_siri_layover(p, now, self.ctrl.siri_alpha)

        # 2. Drawings
        for item in self.ctrl.drawings:
            self._paint_drawing(p, item, now)

        # 3. Motion trail (purple -> blue -> pink)
        n_trail = len(self.ctrl.trail)
        for idx, (pt_x, pt_y, created) in enumerate(self.ctrl.trail):
            age = now - created
            if age > 0.45:
                continue
            alpha = max(0.0, 1.0 - age / 0.45) * 0.65
            t = idx / max(1, n_trail - 1)
            c = QColor(Palette.PURPLE_BRIGHT if t < 0.35 else (Palette.BLUE if t < 0.7 else Palette.PINK))
            c.setAlphaF(alpha)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            lx, ly = pt_x - self.ox, pt_y - self.oy
            r = 4.4 * (1.0 - age * 1.4)
            if r > 0.5:
                p.drawEllipse(QPointF(lx, ly), r, r)

        # 4. Click ripple
        if self.ctrl.ripple is not None:
            rx, ry, rt = self.ctrl.ripple
            age = now - rt
            if age <= 0.6:
                k = age / 0.6
                rad = 8.0 + 28.0 * k
                lx, ly = rx - self.ox, ry - self.oy
                grad = _aurora_gradient(lx - rad, ly - rad, lx + rad, ly + rad, now * 3.0, max(0.0, 0.85 * (1.0 - k)))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(grad, 2.6))
                p.drawEllipse(QPointF(lx, ly), rad, rad)

        # 5. Companion ("Buddy")
        if self.ctrl.visible:
            bx = self.ctrl.buddy_x - self.ox
            by = self.ctrl.buddy_y - self.oy
            if -60 <= bx <= self.ow + 60 and -60 <= by <= self.oh + 60:
                self._paint_buddy(p, bx, by, now)

    def _paint_siri_layover(self, p: QPainter, now: float, alpha: float) -> None:
        """Draw Siri-inspired glowing screen border and bottom-center animated wave & response pill."""
        state = self.ctrl.state
        is_listening = state == "Listening"
        lvl = self.ctrl.smooth_mic if is_listening else 0.32 + 0.14 * math.sin(now * 3.2)

        # A. Screen perimeter aurora glow (rotating conical gradient border)
        cx_screen, cy_screen = self.ow / 2.0, self.oh / 2.0
        angle = (now * (75.0 if is_listening else 45.0)) % 360.0
        edge_grad = QConicalGradient(QPointF(cx_screen, cy_screen), angle)
        c_p = QColor(Palette.PURPLE_BRIGHT)
        c_b = QColor(Palette.BLUE)
        c_pk = QColor(Palette.PINK)
        c_cy = QColor(Palette.CYAN)
        edge_alpha = alpha * (0.48 + 0.38 * min(1.0, lvl))
        for c in (c_p, c_b, c_pk, c_cy):
            c.setAlphaF(edge_alpha)
        edge_grad.setColorAt(0.0, c_p)
        edge_grad.setColorAt(0.28, c_b)
        edge_grad.setColorAt(0.55, c_pk)
        edge_grad.setColorAt(0.80, c_cy)
        edge_grad.setColorAt(1.0, c_p)

        # Soft outer bloom + crisp inner rim
        p.setBrush(Qt.BrushStyle.NoBrush)
        for thickness, mult in ((14.0, 0.16), (7.0, 0.35), (2.6, 0.85)):
            g = QConicalGradient(QPointF(cx_screen, cy_screen), angle)
            for stop, col in ((0.0, Palette.PURPLE_BRIGHT), (0.28, Palette.BLUE), (0.55, Palette.PINK), (0.80, Palette.CYAN), (1.0, Palette.PURPLE_BRIGHT)):
                qc = QColor(col)
                qc.setAlphaF(min(1.0, edge_alpha * mult))
                g.setColorAt(stop, qc)
            p.setPen(QPen(g, thickness))
            inset = thickness / 2.0
            p.drawRoundedRect(QRectF(inset, inset, self.ow - thickness, self.oh - thickness), 14.0, 14.0)

        if not self.primary:
            return

        # B. Top-center Siri floating capsule (1 rem / 16 px more compact)
        pill_w = 312.0
        pill_h = 52.0
        px = (self.ow - pill_w) / 2.0
        py = 20.0 - (1.0 - alpha) * 16.0

        # Response / status caption below the top-center Siri wave
        caption = ""
        if self.ctrl.bubble_text and now < self.ctrl.bubble_expires:
            caption = self.ctrl.bubble_text
        elif is_listening:
            caption = "Listening..."
        elif state == "Thinking":
            caption = "Thinking..."
        elif state == "Working":
            caption = "Responding..."

        if caption:
            font = QFont("Segoe UI Variable", 10, QFont.Weight.DemiBold)
            p.setFont(font)
            fm = p.fontMetrics()
            cap_text = caption[:180]
            cw = min(480.0, max(140.0, float(fm.horizontalAdvance(cap_text)) + 30.0))
            ch = float(fm.boundingRect(0, 0, int(cw - 24), 150, Qt.TextFlag.TextWordWrap, cap_text).height() + 14)
            cx0 = (self.ow - cw) / 2.0
            cy0 = py + pill_h + 10.0
            cap_rect = QRectF(cx0, cy0, cw, ch)
            p.setBrush(QColor(13, 15, 25, int(228 * alpha)))
            p.setPen(QPen(_aurora_gradient(cx0, cy0, cx0 + cw, cy0 + ch, now * 2.2, alpha * 0.85), 1.4))
            p.drawRoundedRect(cap_rect, 14.0, 14.0)
            ink = QColor(Palette.INK)
            ink.setAlphaF(alpha)
            p.setPen(ink)
            p.drawText(cap_rect.adjusted(12, 6, -12, -6), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, cap_text)

        # Glass Siri wave dock
        dock = QRectF(px, py, pill_w, pill_h)
        p.setBrush(QColor(12, 14, 24, int(218 * alpha)))
        p.setPen(QPen(_aurora_gradient(px, py, px + pill_w, py + pill_h, now * 2.4, alpha * 0.9), 1.5))
        p.drawRoundedRect(dock, pill_h / 2.0, pill_h / 2.0)

        # Iridescent Siri Orb on the left of the dock
        orb_cx = px + 28.0
        orb_cy = py + pill_h / 2.0
        orb_r = 13.5 + (3.5 * lvl if is_listening else 1.5 * math.sin(now * 4.0))
        halo = QRadialGradient(QPointF(orb_cx, orb_cy), orb_r * 1.65)
        hc1 = QColor(Palette.PINK if is_listening else Palette.BLUE)
        hc1.setAlphaF(0.45 * alpha)
        halo.setColorAt(0.0, hc1)
        halo.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(orb_cx, orb_cy), orb_r * 1.65, orb_r * 1.65)

        orb_grad = QConicalGradient(QPointF(orb_cx, orb_cy), (now * 140.0) % 360.0)
        for stop, col in ((0.0, Palette.PURPLE_BRIGHT), (0.33, Palette.BLUE), (0.66, Palette.PINK), (1.0, Palette.PURPLE_BRIGHT)):
            qc = QColor(col)
            qc.setAlphaF(alpha)
            orb_grad.setColorAt(stop, qc)
        p.setBrush(orb_grad)
        p.setPen(QPen(QColor(255, 255, 255, int(190 * alpha)), 1.3))
        p.drawEllipse(QPointF(orb_cx, orb_cy), orb_r, orb_r)

        # Inner highlight on orb
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, int(95 * alpha)))
        p.drawEllipse(QPointF(orb_cx - 3.0, orb_cy - 3.8), orb_r * 0.35, orb_r * 0.25)

        # Multi-band animated Siri harmonic sine waves across the dock
        wave_x0 = px + 56.0
        wave_w = pill_w - 74.0
        wave_cy = py + pill_h / 2.0
        amp_base = 3.8 + (15.0 * min(1.0, lvl) if is_listening else 6.8)
        bands = (
            (Palette.PURPLE_BRIGHT, 2.6, 1.0, 4.2, 0.85),
            (Palette.BLUE, 3.3, 1.4, 5.5, 0.78),
            (Palette.PINK, 2.2, 1.9, -4.8, 0.85),
            (Palette.CYAN, 4.0, 0.8, 6.2, 0.55),
        )
        steps = 48
        for col_hex, freq, phase_off, speed, band_alpha in bands:
            path = QPainterPath()
            for i in range(steps + 1):
                u = i / float(steps)
                # Window envelope tapers cleanly to 0 at both ends
                env = math.sin(u * math.pi) ** 1.5
                y_off = math.sin(u * math.pi * freq + now * speed + phase_off) * amp_base * env
                pt = QPointF(wave_x0 + u * wave_w, wave_cy + y_off)
                if i == 0:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
            wc = QColor(col_hex)
            wc.setAlphaF(alpha * band_alpha)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(wc, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawPath(path)

    def _paint_buddy(self, p: QPainter, x: float, y: float, now: float) -> None:
        state = self.ctrl.state
        breath = math.sin(now * 2.6) * 1.5
        shake = math.sin(now * 45.0) * 5.0 if (state == "Error" and now - self.ctrl.state_changed_at < 0.45) else 0.0
        cx = x + shake
        cy = y + breath * 0.5

        is_alert = state in ("Paused", "Waiting for you", "Error")
        alert_hex = Palette.CUTAWAY if state == "Error" else Palette.HOLD

        # Listening audio rings
        if state == "Listening":
            lvl = max(0.08, self.ctrl.smooth_mic)
            for idx in range(2):
                phase = ((now * 1.6 + idx * 0.5) % 1.0)
                r = 16.0 + phase * (18.0 + 20.0 * lvl)
                ring_grad = _aurora_gradient(cx - r, cy - r, cx + r, cy + r, now * 3.0, max(0.0, (1.0 - phase) * 0.72))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(ring_grad, 2.2))
                p.drawEllipse(QPointF(cx, cy), r, r)

        # Thinking spinner arc
        if state == "Thinking":
            arc_grad = _aurora_gradient(cx - 19, cy - 19, cx + 19, cy + 19, now * 4.0, 0.95)
            p.setPen(QPen(arc_grad, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            start_deg = int((now * 260) % 360) * 16
            p.drawArc(QRectF(cx - 19, cy - 19, 38, 38), start_deg, 115 * 16)

        # Soft halo
        grad = QRadialGradient(QPointF(cx, cy), 22.0)
        halo = QColor(alert_hex if is_alert else Palette.PURPLE_BRIGHT)
        halo.setAlpha(105)
        grad.setColorAt(0.0, halo)
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(QPointF(cx, cy), 22.0, 22.0)

        # Core drop/orb (Purple -> Blue -> Pink gradient normally, Amber/Red on Hold/Error)
        if is_alert:
            p.setBrush(QColor(alert_hex))
        else:
            p.setBrush(_aurora_gradient(cx - 11.5, cy - 11.5, cx + 11.5, cy + 11.5, now * 2.0, 1.0))
        p.setPen(QPen(QColor(255, 255, 255, 205), 1.6))
        p.drawEllipse(QPointF(cx, cy), 11.5, 11.5)

        # Inner specular highlight
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 115))
        p.drawEllipse(QPointF(cx - 3.2, cy - 3.5), 3.4, 2.4)

        # Cursor-side speech bubble (shown only when Siri bottom pill isn't showing it, or for quick pointer labels)
        bubble = self.ctrl.bubble_text
        if bubble and now < self.ctrl.bubble_expires and self.ctrl.siri_alpha < 0.2:
            font = QFont("Segoe UI", 10, QFont.Weight.Medium)
            p.setFont(font)
            fm = p.fontMetrics()
            lines = bubble[:180]
            rect_w = min(280, max(90, fm.horizontalAdvance(lines) + 24))
            rect_h = fm.boundingRect(0, 0, rect_w - 20, 120, Qt.TextFlag.TextWordWrap, lines).height() + 18
            bx0 = cx + 18 if cx + 18 + rect_w < self.ow else cx - 18 - rect_w
            by0 = max(12.0, cy - rect_h / 2)
            bg = QColor(14, 17, 28, 236)
            p.setBrush(bg)
            p.setPen(QPen(_aurora_gradient(bx0, by0, bx0 + rect_w, by0 + rect_h, now * 2.0, 0.85), 1.3))
            r = QRectF(bx0, by0, rect_w, rect_h)
            p.drawRoundedRect(r, 10, 10)
            p.setPen(QColor(Palette.INK))
            p.drawText(r.adjusted(10, 8, -10, -8), Qt.TextFlag.TextWordWrap, lines)

    def _paint_drawing(self, p: QPainter, item: DrawItem, now: float) -> None:
        alpha = 1.0
        if item.expires_at is not None:
            rem = item.expires_at - now
            if rem <= 0:
                return
            if rem < 0.8:
                alpha = max(0.0, rem / 0.8)

        c = QColor(item.color)
        c.setAlphaF(c.alphaF() * alpha)
        v = item.verb
        a = item.args
        p.setPen(QPen(c, item.width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))

        def lp(sx: float, sy: float) -> QPointF:
            return QPointF(sx - self.ox, sy - self.oy)

        if v in ("box", "highlight", "rect"):
            x, y, w, h = a["sx"], a["sy"], a["sw"], a["sh"]
            fill = QColor(c)
            fill.setAlphaF(0.14 * alpha)
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(x - self.ox, y - self.oy, w, h), 6, 6)
            if lbl := a.get("label"):
                self._paint_tag(p, x - self.ox, y - self.oy - 24, str(lbl), c, alpha)
        elif v == "circle":
            cx, cy, r = a["sx"], a["sy"], a["sr"]
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(lp(cx, cy), r, r)
            if lbl := a.get("label"):
                self._paint_tag(p, cx - self.ox - 30, cy - self.oy - r - 24, str(lbl), c, alpha)
        elif v == "ellipse":
            x, y, w, h = a["sx"], a["sy"], a["sw"], a["sh"]
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(x - self.ox, y - self.oy, w, h))
        elif v in ("line", "arrow"):
            p1 = lp(a["sx1"], a["sy1"])
            p2 = lp(a["sx2"], a["sy2"])
            p.drawLine(p1, p2)
            if v == "arrow":
                ang = math.atan2(p2.y() - p1.y(), p2.x() - p1.x())
                head = 12.0
                a1 = QPointF(p2.x() - head * math.cos(ang - 0.45), p2.y() - head * math.sin(ang - 0.45))
                a2 = QPointF(p2.x() - head * math.cos(ang + 0.45), p2.y() - head * math.sin(ang + 0.45))
                p.drawLine(p2, a1)
                p.drawLine(p2, a2)
            if lbl := a.get("label"):
                mx = (p1.x() + p2.x()) / 2
                my = (p1.y() + p2.y()) / 2 - 22
                self._paint_tag(p, mx, my, str(lbl), c, alpha)
        elif v in ("stroke", "pen", "marker"):
            pts = a.get("spts") or []
            if len(pts) >= 2:
                if v == "marker":
                    mc = QColor(c)
                    mc.setAlphaF(0.32 * alpha)
                    p.setPen(QPen(mc, max(12.0, item.width), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                path = QPainterPath(lp(pts[0][0], pts[0][1]))
                for px, py in pts[1:]:
                    path.lineTo(lp(px, py))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(path)
        elif v == "step":
            cx, cy = a["sx"] - self.ox, a["sy"] - self.oy
            k = str(a.get("k", 1))
            p.setBrush(c)
            p.setPen(QPen(QColor(255, 255, 255, int(220 * alpha)), 1.5))
            p.drawEllipse(QPointF(cx, cy), 14, 14)
            p.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            p.setPen(QColor("#FFFFFF"))
            p.drawText(QRectF(cx - 14, cy - 14, 28, 28), Qt.AlignmentFlag.AlignCenter, k)
            if lbl := a.get("label"):
                self._paint_tag(p, cx + 18, cy - 12, str(lbl), c, alpha)
        elif v in ("label", "text", "card"):
            tx, ty = a["sx"] - self.ox, a["sy"] - self.oy
            self._paint_tag(p, tx, ty, str(a.get("text", "")), c, alpha, card=(v == "card"))

    def _paint_tag(
        self, p: QPainter, x: float, y: float, text: str, border: QColor, alpha: float, card: bool = False
    ) -> None:
        p.setFont(QFont("Segoe UI", 10, QFont.Weight.Medium))
        fm = p.fontMetrics()
        max_w = 340 if card else 240
        rect = fm.boundingRect(0, 0, max_w, 260, Qt.TextFlag.TextWordWrap, text)
        box = QRectF(max(6.0, x), max(6.0, y), rect.width() + 18, rect.height() + 12)
        bg = QColor(14, 17, 28, int(235 * alpha))
        p.setBrush(bg)
        p.setPen(QPen(border, 1.2))
        p.drawRoundedRect(box, 8, 8)
        ink = QColor(Palette.INK)
        ink.setAlphaF(alpha)
        p.setPen(ink)
        p.drawText(box.adjusted(9, 6, -9, -6), Qt.TextFlag.TextWordWrap, text)


class OverlayController:
    """Coordinates multi-monitor overlay canvases, Siri listening/responding layover, companion spring physics, drawings, answer card, and confirmation pill."""

    def __init__(
        self,
        on_confirm: Callable[[str, bool], None],
        on_draw_event: Callable[[str, list[str] | None], None],
        on_answer_insert: Callable[[str], None],
    ) -> None:
        self.on_confirm = on_confirm
        self.on_draw_event = on_draw_event
        self.on_answer_insert = on_answer_insert

        self.visible = True
        self.follow_cursor = True
        self.exclude_from_capture = True
        self.state = "Idle"
        self.state_changed_at = time.monotonic()
        self.mic_level = 0.0
        self.smooth_mic = 0.0
        self.siri_alpha = 0.0
        self.bubble_text = ""
        self.bubble_expires = 0.0

        pt = QCursor.pos()
        self.buddy_x = float(pt.x())
        self.buddy_y = float(pt.y())
        self.target_x = float(pt.x())
        self.target_y = float(pt.y())
        self.preview_active = False
        self.trail: list[tuple[float, float, float]] = []
        self.ripple: tuple[float, float, float] | None = None
        self.drawings: list[DrawItem] = []

        self.canvases: list[OverlayScreenCanvas] = []
        self.confirm_pill = ConfirmationPillWindow()
        self.confirm_pill.responded.connect(self.on_confirm)
        self.answer_card = AnswerCardWindow()
        self.answer_card.insert_requested.connect(self.on_answer_insert)
        self.answer_card.closed_by_user.connect(self._on_answer_closed)

        self._rebuild_canvases()
        self._anim = QTimer()
        self._anim.setInterval(16)  # ~60fps
        self._anim.timeout.connect(self._tick)
        self._anim.start()

    def _rebuild_canvases(self) -> None:
        for c in self.canvases:
            c.close()
        self.canvases.clear()
        screens = QGuiApplication.screens()
        prim = QGuiApplication.primaryScreen()
        if not screens:
            for d in enumerate_displays():
                canvas = OverlayScreenCanvas((d.left, d.top, d.width, d.height), self, primary=d.primary)
                canvas.show()
                canvas.apply_flags(self.exclude_from_capture)
                self.canvases.append(canvas)
            return
        for scr in screens:
            geo = scr.geometry()
            canvas = OverlayScreenCanvas((geo.x(), geo.y(), geo.width(), geo.height()), self, primary=(scr == prim))
            canvas.show()
            canvas.apply_flags(self.exclude_from_capture)
            self.canvases.append(canvas)

    def _phys_to_qt(self, px: float, py: float) -> tuple[float, float]:
        """Convert Win32 physical screen pixels into Qt logical DIP coordinates."""
        screens = QGuiApplication.screens()
        if not screens:
            return px, py
        for scr in screens:
            geo = scr.geometry()
            dpr = scr.devicePixelRatio() or 1.0
            left_p = geo.x() * dpr
            top_p = geo.y() * dpr
            w_p = geo.width() * dpr
            h_p = geo.height() * dpr
            if left_p <= px <= left_p + w_p and top_p <= py <= top_p + h_p:
                return geo.x() + (px - left_p) / dpr, geo.y() + (py - top_p) / dpr
        prim = QGuiApplication.primaryScreen() or screens[0]
        dpr = prim.devicePixelRatio() or 1.0
        return px / dpr, py / dpr

    def _phys_len_to_qt(self, length: float) -> float:
        prim = QGuiApplication.primaryScreen()
        dpr = (prim.devicePixelRatio() if prim else 1.0) or 1.0
        return length / dpr

    def set_capture_visibility(self, visible_to_model: bool) -> None:
        self.exclude_from_capture = not visible_to_model
        for c in self.canvases:
            c.apply_flags(self.exclude_from_capture)

    def set_state(self, state: str, detail: str = "") -> None:
        self.state = state
        self.state_changed_at = time.monotonic()
        if state == "Error" and detail:
            self.show_bubble(detail, 4.0)

    def set_preview(self, x: float, y: float, active: bool) -> None:
        self.preview_active = active
        if active:
            qx, qy = self._phys_to_qt(x, y)
            self.target_x = qx
            self.target_y = qy
            self.ripple = (qx, qy, time.monotonic())

    def show_bubble(self, text: str, duration_s: float = 5.0) -> None:
        self.bubble_text = text
        self.bubble_expires = time.monotonic() + duration_s

    def show_confirm(self, confirm_id: str, summary: str, countdown_s: float) -> None:
        self.set_state("Waiting for you")
        self.confirm_pill.show_request(confirm_id, summary, countdown_s, (int(self.buddy_x), int(self.buddy_y)))

    def dismiss_confirm(self) -> None:
        self.confirm_pill.dismiss()

    def clear_drawings(self, by_user: bool = True) -> None:
        names = [d.name for d in self.drawings if d.name]
        had = bool(self.drawings) or self.answer_card.isVisible()
        self.drawings.clear()
        self.answer_card.hide()
        if by_user and had:
            self.on_draw_event("cleared", names or None)

    def _on_answer_closed(self, item_id: str) -> None:
        self.on_draw_event("dismissed", [item_id] if item_id else None)

    def handle_ink_draw(self, data: dict[str, Any]) -> None:
        shape = str(data.get("shape", ""))
        params = data.get("params") or {}
        if shape == "clear":
            self.clear_drawings(by_user=False)
            return
        disp = enumerate_displays()[0]
        sx, sy = self._phys_to_qt(disp.left + float(params.get("x", 0)), disp.top + float(params.get("y", 0)))
        sx1, sy1 = self._phys_to_qt(disp.left + float(params.get("x1", 0)), disp.top + float(params.get("y1", 0)))
        sx2, sy2 = self._phys_to_qt(disp.left + float(params.get("x2", 40)), disp.top + float(params.get("y2", 40)))
        color = resolve_draw_color(data.get("color"), Palette.SKY)
        ttl_s = max(0.3, float(data.get("ttl_ms", 1200)) / 1000.0)
        now = time.monotonic()
        verb = "box" if shape == "rect" else shape
        mapped = {
            "sx": sx,
            "sy": sy,
            "sw": self._phys_len_to_qt(float(params.get("w", 40))),
            "sh": self._phys_len_to_qt(float(params.get("h", 40))),
            "sr": self._phys_len_to_qt(float(params.get("r", 24))),
            "sx1": sx1,
            "sy1": sy1,
            "sx2": sx2,
            "sy2": sy2,
            "text": str(params.get("text", "")),
        }
        self._append_item(DrawItem(uuid.uuid4().hex[:8], verb, mapped, color, 2.5, False, now, now + ttl_s))

    def handle_draw_command(self, payload: dict[str, Any]) -> None:
        verb = str(payload.get("verb", ""))
        args = payload.get("args") or {}
        disp = payload.get("display") or {"left": 0, "top": 0, "width": 1920, "height": 1080}
        fw, fh = payload.get("frame_size") or [1920, 1080]
        pw_rects: list[tuple[int, int, int, int]] = payload.get("password_rects") or []
        sx_scale = float(disp["width"]) / float(max(1, fw))
        sy_scale = float(disp["height"]) / float(max(1, fh))

        def to_s(fx: float, fy: float) -> tuple[float, float]:
            return self._phys_to_qt(disp["left"] + fx * sx_scale, disp["top"] + fy * sy_scale)

        def len_s(val: float, axis_scale: float) -> float:
            return self._phys_len_to_qt(val * axis_scale)

        if verb == "clear":
            self.clear_drawings(by_user=False)
            return
        if verb == "erase":
            eid = args.get("id")
            if eid:
                self.drawings = [d for d in self.drawings if d.name != eid]
            elif "x" in args:
                ex = disp["left"] + float(args["x"]) * sx_scale
                ey = disp["top"] + float(args["y"]) * sy_scale
                ew = float(args["w"]) * sx_scale
                eh = float(args["h"]) * sy_scale
                self.drawings = [
                    d for d in self.drawings if not (d.screen_rect and _rects_overlap(d.screen_rect, (int(ex), int(ey), int(ew), int(eh))))
                ]
            return

        if verb.startswith("el_"):
            verb = verb[3:]

        if verb == "answer":
            txt = str(args.get("text", ""))
            pos = to_s(float(args["x"]), float(args["y"])) if "x" in args and "y" in args else None
            self.answer_card.show_answer(str(args.get("id") or "answer"), txt, (int(pos[0]), int(pos[1])) if pos else None)
            return

        color = resolve_draw_color(args.get("color"))
        width = float(args.get("width", 2.8))
        keep = bool(args.get("keep", False))
        name = args.get("id")
        now = time.monotonic()
        expires = None if keep else now + DEFAULT_TTL_S

        mapped: dict[str, Any] = dict(args)
        # Keep physical pixel rect for password-field overlap check against UIA physical rects
        phys_rect: tuple[float, float, float, float] | None = None
        if verb in ("box", "highlight", "ellipse"):
            px, py = disp["left"] + float(args.get("x", 0)) * sx_scale, disp["top"] + float(args.get("y", 0)) * sy_scale
            pw, ph = float(args.get("w", 40)) * sx_scale, float(args.get("h", 40)) * sy_scale
            sx, sy = self._phys_to_qt(px, py)
            sw, sh = len_s(float(args.get("w", 40)), sx_scale), len_s(float(args.get("h", 40)), sy_scale)
            mapped.update({"sx": sx, "sy": sy, "sw": sw, "sh": sh})
            phys_rect = (px, py, pw, ph)
        elif verb == "circle":
            px, py = disp["left"] + float(args.get("x", 0)) * sx_scale, disp["top"] + float(args.get("y", 0)) * sy_scale
            pr = float(args.get("r", 24)) * sx_scale
            sx, sy = self._phys_to_qt(px, py)
            sr = len_s(float(args.get("r", 24)), sx_scale)
            mapped.update({"sx": sx, "sy": sy, "sr": sr})
            phys_rect = (px - pr, py - pr, pr * 2, pr * 2)
        elif verb in ("line", "arrow"):
            px1, py1 = disp["left"] + float(args.get("x1", 0)) * sx_scale, disp["top"] + float(args.get("y1", 0)) * sy_scale
            px2, py2 = disp["left"] + float(args.get("x2", 0)) * sx_scale, disp["top"] + float(args.get("y2", 0)) * sy_scale
            sx1, sy1 = self._phys_to_qt(px1, py1)
            sx2, sy2 = self._phys_to_qt(px2, py2)
            mapped.update({"sx1": sx1, "sy1": sy1, "sx2": sx2, "sy2": sy2})
            phys_rect = (min(px1, px2), min(py1, py2), abs(px2 - px1) + 4, abs(py2 - py1) + 4)
        elif verb in ("step", "label", "text", "card"):
            px, py = disp["left"] + float(args.get("x", 0)) * sx_scale, disp["top"] + float(args.get("y", 0)) * sy_scale
            sx, sy = self._phys_to_qt(px, py)
            mapped.update({"sx": sx, "sy": sy})
            phys_rect = (px, py, 40, 40)
        elif verb in ("stroke", "pen", "marker"):
            pts = args.get("points") or []
            ppts = [(disp["left"] + float(px) * sx_scale, disp["top"] + float(py) * sy_scale) for px, py in pts]
            mapped["spts"] = [self._phys_to_qt(px, py) for px, py in ppts]
            if ppts:
                xs = [p[0] for p in ppts]
                ys = [p[1] for p in ppts]
                phys_rect = (min(xs), min(ys), max(xs) - min(xs) + 4, max(ys) - min(ys) + 4)

        if phys_rect is not None and any(_rects_overlap(phys_rect, pwr) for pwr in pw_rects):
            return

        if name:
            self.drawings = [d for d in self.drawings if d.name != name]
        self._append_item(DrawItem(uuid.uuid4().hex[:8], verb, mapped, color, width, keep, now, expires, name, phys_rect))

    def _append_item(self, item: DrawItem) -> None:
        if item.keep:
            kept = [d for d in self.drawings if d.keep]
            if len(kept) >= MAX_KEPT:
                self.drawings.remove(kept[0])
        while len(self.drawings) >= MAX_DRAWINGS:
            unkept = next((d for d in self.drawings if not d.keep), None)
            self.drawings.remove(unkept or self.drawings[0])
        self.drawings.append(item)

    def _tick(self) -> None:
        now = time.monotonic()
        self.drawings = [d for d in self.drawings if d.expires_at is None or d.expires_at > now]
        self.trail = [t for t in self.trail if now - t[2] <= 0.45]

        # Smooth Siri layover fade + mic amplitude smoothing
        self.smooth_mic += (self.mic_level - self.smooth_mic) * 0.28
        speaking_or_responding = bool(self.bubble_text and now < self.bubble_expires and self.state != "Error")
        siri_active = self.state in ("Listening", "Thinking", "Working") or speaking_or_responding
        target_alpha = 1.0 if siri_active else 0.0
        self.siri_alpha += (target_alpha - self.siri_alpha) * 0.16

        if not self.preview_active and self.follow_cursor and self.state in ("Idle", "Listening", "Done"):
            pt = QCursor.pos()
            self.target_x = float(pt.x()) + 16.0
            self.target_y = float(pt.y()) + 16.0

        dx = self.target_x - self.buddy_x
        dy = self.target_y - self.buddy_y
        dist = math.hypot(dx, dy)
        if dist > 0.6:
            self.buddy_x += dx * 0.24
            self.buddy_y += dy * 0.24
            if dist > 8.0:
                self.trail.append((self.buddy_x, self.buddy_y, now))
        else:
            self.buddy_x = self.target_x
            self.buddy_y = self.target_y

        for c in self.canvases:
            c.update()

    def shutdown(self) -> None:
        self._anim.stop()
        self.confirm_pill.close()
        self.answer_card.close()
        for c in self.canvases:
            c.close()
