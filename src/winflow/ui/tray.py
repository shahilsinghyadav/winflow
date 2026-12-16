"""Windows System Tray icon with dynamic Purple-Blue-Pink gradient rendering and context menu."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .theme import Palette


def make_tray_icon(gradient_stops: tuple[str, str, str] | None = None, solid: str | None = None) -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if gradient_stops is not None:
        grad = QLinearGradient(QPointF(10, 10), QPointF(54, 54))
        grad.setColorAt(0.0, QColor(gradient_stops[0]))
        grad.setColorAt(0.5, QColor(gradient_stops[1]))
        grad.setColorAt(1.0, QColor(gradient_stops[2]))
        p.setBrush(grad)
    else:
        p.setBrush(QColor(solid or Palette.PURPLE_BRIGHT))
    p.setPen(QPen(QColor(255, 255, 255, 220), 3.5))
    p.drawEllipse(10, 10, 44, 44)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 130))
    p.drawEllipse(20, 18, 12, 9)
    p.end()
    return QIcon(pix)


class WinflowTray(QSystemTrayIcon):
    open_popover = Signal()
    open_settings = Signal()
    open_history = Signal()
    stop_all = Signal()
    clear_drawings = Signal()
    quit_app = Signal()

    def __init__(self) -> None:
        super().__init__()
        aurora = (Palette.PURPLE, Palette.BLUE, Palette.PINK)
        listening = (Palette.PURPLE_BRIGHT, Palette.CYAN, Palette.PINK)
        thinking = (Palette.BLUE, Palette.PURPLE_BRIGHT, Palette.CYAN)
        self._icons = {
            "Idle": make_tray_icon(gradient_stops=aurora),
            "Ready": make_tray_icon(gradient_stops=aurora),
            "Listening": make_tray_icon(gradient_stops=listening),
            "Thinking": make_tray_icon(gradient_stops=thinking),
            "Working": make_tray_icon(gradient_stops=aurora),
            "Paused": make_tray_icon(solid=Palette.HOLD),
            "Waiting for you": make_tray_icon(solid=Palette.HOLD),
            "Error": make_tray_icon(solid=Palette.CUTAWAY),
            "Off": make_tray_icon(solid=Palette.INK3),
        }
        self.setIcon(self._icons["Off"])
        self.setToolTip("Winflow — Connecting...")

        menu = QMenu()
        a_open = QAction("Open Winflow", menu)
        a_open.triggered.connect(self.open_popover.emit)
        menu.addAction(a_open)

        a_stop = QAction("Stop (Esc×2)", menu)
        a_stop.triggered.connect(self.stop_all.emit)
        menu.addAction(a_stop)

        a_clr = QAction("Clear Drawings (Esc)", menu)
        a_clr.triggered.connect(self.clear_drawings.emit)
        menu.addAction(a_clr)

        menu.addSeparator()
        a_hist = QAction("History & Routines", menu)
        a_hist.triggered.connect(self.open_history.emit)
        menu.addAction(a_hist)

        a_set = QAction("Settings...", menu)
        a_set.triggered.connect(self.open_settings.emit)
        menu.addAction(a_set)

        menu.addSeparator()
        a_quit = QAction("Quit Winflow", menu)
        a_quit.triggered.connect(self.quit_app.emit)
        menu.addAction(a_quit)

        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_popover.emit()

    def set_status(self, state: str, detail: str = "") -> None:
        self.setIcon(self._icons.get(state, self._icons["Ready"]))
        self.setToolTip(f"Winflow — {state}" + (f": {detail}" if detail else ""))
