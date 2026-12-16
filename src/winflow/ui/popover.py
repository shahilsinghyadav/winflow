"""Winflow tray flyout popover window."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..config import WinflowConfig
from ..credentials import has_api_key
from .theme import Palette


class PopoverWindow(QWidget):
    """Compact Windows taskbar flyout for asking, switching modes, and watching tasks."""

    ask_submitted = Signal(str)
    mic_toggled = Signal()
    mode_changed = Signal(str)
    live_toggled = Signal(bool)
    stop_clicked = Signal()
    reconnect_clicked = Signal()
    settings_clicked = Signal()
    history_clicked = Signal()
    clear_drawings_clicked = Signal()
    save_routine_clicked = Signal(dict)

    def __init__(self, cfg: WinflowConfig) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool,
        )
        self.cfg = cfg
        self._listening = False
        self._live_on = False
        self._active_task_id: Any = None
        self._candidate_routine: dict[str, Any] | None = None
        self._recent_tasks: list[dict[str, Any]] = []
        self.setFixedWidth(388)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("Winflow")
        title.setStyleSheet("font-size: 15px; font-weight: 700;")
        hdr.addWidget(title)
        hdr.addStretch()

        self._status_dot = QLabel("●")
        self._status_dot.setStyleSheet(f"color: {Palette.HOLD}; font-size: 10px;")
        hdr.addWidget(self._status_dot)

        self._status_lbl = QLabel("Connecting")
        self._status_lbl.setStyleSheet(f"color: {Palette.INK2}; font-size: 12px;")
        hdr.addWidget(self._status_lbl)

        settings_btn = QPushButton("Settings")
        settings_btn.setFixedHeight(26)
        settings_btn.clicked.connect(self.settings_clicked.emit)
        hdr.addWidget(settings_btn)
        root.addLayout(hdr)

        # Privacy share line
        self._share_lbl = QLabel("")
        self._share_lbl.setStyleSheet(f"color: {Palette.CANOPY}; font-size: 11px;")
        self._share_lbl.setWordWrap(True)
        root.addWidget(self._share_lbl)

        # Warning banner (brain offline or missing API key)
        self._banner = QFrame()
        self._banner.setObjectName("Card")
        b_lay = QHBoxLayout(self._banner)
        b_lay.setContentsMargins(10, 8, 10, 8)
        self._banner_txt = QLabel("")
        self._banner_txt.setWordWrap(True)
        self._banner_txt.setStyleSheet(f"color: {Palette.HOLD}; font-size: 12px; border: none;")
        b_lay.addWidget(self._banner_txt, 1)
        self._banner_btn = QPushButton("Retry")
        self._banner_btn.clicked.connect(self.reconnect_clicked.emit)
        b_lay.addWidget(self._banner_btn)
        self._banner.hide()
        root.addWidget(self._banner)

        # Ask bar
        ask_row = QHBoxLayout()
        ask_row.setSpacing(6)
        self._mic_btn = QPushButton("Mic")
        self._mic_btn.setFixedSize(46, 36)
        self._mic_btn.clicked.connect(self.mic_toggled.emit)
        ask_row.addWidget(self._mic_btn)

        self._ask_edit = QLineEdit()
        self._ask_edit.setPlaceholderText("Ask Winflow to do something...")
        self._ask_edit.setFixedHeight(36)
        self._ask_edit.returnPressed.connect(self._submit_ask)
        ask_row.addWidget(self._ask_edit, 1)

        send_btn = QPushButton("Go")
        send_btn.setObjectName("PrimaryBtn")
        send_btn.setFixedSize(44, 36)
        send_btn.clicked.connect(self._submit_ask)
        ask_row.addWidget(send_btn)
        root.addLayout(ask_row)

        self._hint_lbl = QLabel("")
        self._hint_lbl.setStyleSheet(f"color: {Palette.INK3}; font-size: 11px;")
        root.addWidget(self._hint_lbl)

        # Mode segmented switcher + Live toggle
        mode_card = QFrame()
        mode_card.setObjectName("Card")
        mode_lay = QHBoxLayout(mode_card)
        mode_lay.setContentsMargins(4, 4, 4, 4)
        mode_lay.setSpacing(4)
        self._mode_btns: dict[str, QPushButton] = {}
        for key, label in (
            ("dry-run", "Dry-run"),
            ("background", "Background"),
            ("drive", "Drive"),
            ("guide", "Guide"),
        ):
            btn = QPushButton(label)
            btn.setObjectName("ModeBtn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _c, k=key: self._on_mode_click(k))
            mode_lay.addWidget(btn, 1)
            self._mode_btns[key] = btn

        self._live_btn = QPushButton("Live")
        self._live_btn.setObjectName("ModeBtn")
        self._live_btn.setCheckable(True)
        self._live_btn.setToolTip("Always-on voice + live screen mode (listens continuously, watches screen, acts directly)")
        self._live_btn.clicked.connect(self._on_live_click)
        mode_lay.addWidget(self._live_btn)
        root.addWidget(mode_card)

        # Active task card
        self._task_card = QFrame()
        self._task_card.setObjectName("Card")
        t_lay = QVBoxLayout(self._task_card)
        t_lay.setContentsMargins(10, 8, 10, 8)
        t_lay.setSpacing(6)
        t_hdr = QHBoxLayout()
        self._task_title = QLabel("Running task")
        self._task_title.setStyleSheet("font-weight: 600; border: none;")
        t_hdr.addWidget(self._task_title, 1)
        stop_btn = QPushButton("Stop")
        stop_btn.setObjectName("DangerBtn")
        stop_btn.setFixedHeight(24)
        stop_btn.clicked.connect(self._on_stop_clicked)
        t_hdr.addWidget(stop_btn)
        t_lay.addLayout(t_hdr)
        self._task_notes = QLabel("")
        self._task_notes.setWordWrap(True)
        self._task_notes.setStyleSheet(f"color: {Palette.INK2}; font-size: 12px; border: none;")
        t_lay.addWidget(self._task_notes)
        self._task_card.hide()
        root.addWidget(self._task_card)

        # Routine save candidate banner
        self._routine_card = QFrame()
        self._routine_card.setObjectName("Card")
        r_lay = QHBoxLayout(self._routine_card)
        r_lay.setContentsMargins(10, 8, 10, 8)
        self._routine_lbl = QLabel("Save last workflow as a routine?")
        self._routine_lbl.setWordWrap(True)
        self._routine_lbl.setStyleSheet(f"color: {Palette.CANOPY}; font-size: 12px; border: none;")
        r_lay.addWidget(self._routine_lbl, 1)
        save_r_btn = QPushButton("Save")
        save_r_btn.setObjectName("PrimaryBtn")
        save_r_btn.clicked.connect(self._emit_save_routine)
        r_lay.addWidget(save_r_btn)
        self._routine_card.hide()
        root.addWidget(self._routine_card)

        # Recent tasks
        self._recent_lbl = QLabel("No tasks yet in this session.")
        self._recent_lbl.setStyleSheet(f"color: {Palette.INK3}; font-size: 12px;")
        self._recent_lbl.setWordWrap(True)
        root.addWidget(self._recent_lbl)

        # Footer
        foot = QHBoxLayout()
        hist_btn = QPushButton("History & Routines")
        hist_btn.clicked.connect(self.history_clicked.emit)
        foot.addWidget(hist_btn)

        clr_btn = QPushButton("Clear Ink (Esc)")
        clr_btn.clicked.connect(self.clear_drawings_clicked.emit)
        foot.addWidget(clr_btn)
        foot.addStretch()
        root.addLayout(foot)

        self.refresh_from_config()

    def refresh_from_config(self) -> None:
        scope = (
            f"Private ({self.cfg.private_target_app})"
            if self.cfg.capture_scope == "app" and self.cfg.private_target_app
            else "Whole screen"
        )
        self._share_lbl.setText(f"● {scope} → {self.cfg.provider_spec()}")
        loop_note = "Continuous loop on" if self.cfg.jarvis_continuous else "Auto-stops on pause"
        self._hint_lbl.setText(f"Tap {self.cfg.talk_shortcut} or Mic • {loop_note} • Live stays always-on • Esc×2 stops")
        self._mic_btn.setToolTip(
            "Start continuous voice listening (re-arms after tasks)"
            if self.cfg.jarvis_continuous
            else "Start voice listening (auto-stops when you finish speaking)"
        )
        for k, btn in self._mode_btns.items():
            btn.setChecked(k == self.cfg.mode)
            if k == "drive":
                btn.setEnabled(self.cfg.drive_consent)
                btn.setToolTip("" if self.cfg.drive_consent else "Enable 'Allow Drive mode' in Settings > Safety")

        # Check key availability
        needs_env = {"openrouter", "openai", "anthropic", "gemini", "deepseek", "vercel"}.intersection({self.cfg.provider})
        if needs_env and not has_api_key(self.cfg.provider):
            self._banner_txt.setText(f"No API key saved for {self.cfg.provider}. Add one in Settings > Models.")
            self._banner_btn.setText("Open Models")
            self._banner.show()
        elif self.cfg.provider == "fake":
            self._banner_txt.setText("Demo mode active (offline scripted dry-run).")
            self._banner_btn.setText("Pick Model")
            self._banner.show()
        else:
            self._banner.hide()

    def set_connection_status(self, status: str, note: str = "") -> None:
        colors = {
            "connected": (Palette.LANDED, "Ready"),
            "connecting": (Palette.HOLD, "Connecting"),
            "unreachable": (Palette.CUTAWAY, "Unreachable"),
            "off": (Palette.INK3, "Disconnected"),
        }
        col, label = colors.get(status, (Palette.INK3, status))
        self._status_dot.setStyleSheet(f"color: {col}; font-size: 10px;")
        self._status_lbl.setText(label)
        if status == "unreachable" and note:
            self._banner_txt.setText(note[:160])
            self._banner_btn.setText("Retry")
            self._banner.show()
        elif status == "connected":
            self.refresh_from_config()

    def set_activity_label(self, label: str) -> None:
        self._status_lbl.setText(label or "Ready")

    def show_error(self, message: str) -> None:
        self._banner_txt.setText(message[:220])
        self._banner_btn.setText("Settings")
        self._banner.show()
        self.adjustSize()

    def set_listening(self, listening: bool) -> None:
        self._listening = listening
        self._mic_btn.setStyleSheet(
            f"background: {Palette.GRADIENT_CSS}; color: #FFFFFF; border: none; font-weight: 700;"
            if listening
            else ""
        )

    def set_live(self, on: bool) -> None:
        self._live_on = on
        self._live_btn.setChecked(on)

    def handle_task_updated(self, data: dict[str, Any]) -> None:
        state = str(data.get("state", ""))
        title = str(data.get("title", "Task"))
        notes = data.get("notes")
        note_txt = "\n".join(notes[-4:]) if isinstance(notes, list) else str(notes or "")
        if state in ("active", "queued"):
            self._active_task_id = data.get("task_id")
            self._task_title.setText(title)
            self._task_notes.setText(note_txt or "Planning...")
            self._task_card.show()
        else:
            self._task_card.hide()
            self._active_task_id = None
            self._recent_tasks.insert(0, {"title": title, "state": state, "note": note_txt})
            self._recent_tasks = self._recent_tasks[:4]
            lines = [f"• [{t['state']}] {t['title']}" for t in self._recent_tasks]
            self._recent_lbl.setText("\n".join(lines))
        self.adjustSize()

    def show_routine_candidate(self, routine: dict[str, Any]) -> None:
        self._candidate_routine = routine
        self._routine_lbl.setText(f'Save routine for "{routine.get("request", "")}"?')
        self._routine_card.show()
        self.adjustSize()

    def _on_stop_clicked(self) -> None:
        self._task_notes.setText("Stopping...")
        self.stop_clicked.emit()

    def _emit_save_routine(self) -> None:
        if self._candidate_routine:
            self.save_routine_clicked.emit(self._candidate_routine)
        self._candidate_routine = None
        self._routine_card.hide()

    def _submit_ask(self) -> None:
        txt = self._ask_edit.text().strip()
        if not txt:
            return
        self._ask_edit.clear()
        self.ask_submitted.emit(txt)

    def _on_mode_click(self, mode: str) -> None:
        for k, b in self._mode_btns.items():
            b.setChecked(k == mode)
        self.mode_changed.emit(mode)

    def _on_live_click(self) -> None:
        self.live_toggled.emit(self._live_btn.isChecked())

    def popup_near_tray(self) -> None:
        self.refresh_from_config()
        self.adjustSize()
        pos = QCursor.pos()
        scr = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        geo = scr.availableGeometry() if scr else self.geometry()
        x = min(geo.right() - self.width() - 12, max(geo.left() + 12, pos.x() - self.width() // 2))
        y = geo.bottom() - self.height() - 12
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self._ask_edit.setFocus()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self.hide()
        super().changeEvent(event)
