"""Main Winflow desktop application entrypoint."""

from __future__ import annotations

import atexit
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .brain.session import SessionController
from .config import WinflowConfig
from .ui.history import HistoryWindow
from .ui.onboarding import OnboardingWindow
from .ui.overlay import OverlayController
from .ui.popover import PopoverWindow
from .ui.settings import SettingsWindow
from .ui.theme import APP_STYLESHEET
from .ui.tray import WinflowTray
from .win32.dpi import ensure_dpi_aware


class WinflowApp:
    def __init__(self) -> None:
        ensure_dpi_aware()
        self.cfg = WinflowConfig.load()
        self.session = SessionController(self.cfg)
        self.overlay = OverlayController(
            on_confirm=self.session.reply_confirm,
            on_draw_event=self.session.send_draw_event,
            on_answer_insert=self.session.insert_answer,
        )
        self.overlay.visible = self.cfg.show_buddy
        self.overlay.follow_cursor = self.cfg.follow_cursor
        self.overlay.set_capture_visibility(
            self.cfg.drawing_on and self.cfg.drawings_visible and self.cfg.capture_scope == "screen"
        )

        self.tray = WinflowTray()
        self.popover = PopoverWindow(self.cfg)
        self.settings = SettingsWindow(self.cfg)
        self.history = HistoryWindow()
        self.onboarding = OnboardingWindow(self.cfg)

        self._wire_signals()
        atexit.register(self.session.shutdown)
        self.tray.show()

        if not self.cfg.onboarding_complete:
            self.onboarding.show()
            self.onboarding.raise_()
        else:
            self.session.connect_session()

    def _wire_signals(self) -> None:
        # Session -> Overlay & UI
        self.session.connection_changed.connect(self._on_conn)
        self.session.label_changed.connect(self._on_label)
        self.session.task_updated.connect(self.popover.handle_task_updated)
        self.session.say_received.connect(lambda txt: self.overlay.show_bubble(txt, 5.5))
        self.session.error_received.connect(self._on_error)
        self.session.confirm_requested.connect(self._on_confirm_req)
        self.session.confirm_dismissed.connect(self.overlay.dismiss_confirm)
        self.session.ink_draw_received.connect(self.overlay.handle_ink_draw)
        self.session.draw_command_received.connect(self.overlay.handle_draw_command)
        self.session.point_received.connect(self._on_point)
        self.session.buddy_preview.connect(self.overlay.set_preview)
        self.session.mic_level_changed.connect(self._on_mic_level)
        self.session.listening_changed.connect(self._on_listening)
        self.session.live_state_changed.connect(self._on_live_state)
        self.session.live_transcript_received.connect(self._on_live_transcript)
        self.session.routine_candidate.connect(self.popover.show_routine_candidate)
        self.session.notice_received.connect(lambda txt: self.overlay.show_bubble(txt, 3.5))
        self.session.escape_cleared.connect(lambda: self.overlay.clear_drawings(by_user=True))
        self.session.session_stopped.connect(self._on_stopped)

        # Tray & Popover -> Session
        self.tray.open_popover.connect(self.popover.popup_near_tray)
        self.tray.open_settings.connect(self._show_settings)
        self.tray.open_history.connect(self._show_history)
        self.tray.stop_all.connect(lambda: self.session.stop_task())
        self.tray.clear_drawings.connect(lambda: self.overlay.clear_drawings(by_user=True))
        self.tray.quit_app.connect(self._quit)

        self.popover.ask_submitted.connect(self._on_ask_submitted)
        self.popover.mic_toggled.connect(self._toggle_mic)
        self.popover.mode_changed.connect(self._change_mode)
        self.popover.live_toggled.connect(self.session.toggle_live)
        self.popover.stop_clicked.connect(lambda: self.session.stop_task())
        self.popover.reconnect_clicked.connect(self._banner_action)
        self.popover.settings_clicked.connect(self._show_settings)
        self.popover.history_clicked.connect(self._show_history)
        self.popover.clear_drawings_clicked.connect(lambda: self.overlay.clear_drawings(by_user=True))
        self.popover.save_routine_clicked.connect(self.history.save_candidate)

        # Settings, History & Onboarding
        self.settings.config_applied.connect(self._on_config_applied)
        self.settings.onboarding_requested.connect(self._rerun_onboarding)
        self.history.run_routine_requested.connect(lambda t: self.session.send_text(t, routine_only=True))
        self.history.routines_updated.connect(self.session.push_routines)
        self.onboarding.completed.connect(self._on_onboarding_done)

    def _on_conn(self, status: str, note: str) -> None:
        self.popover.set_connection_status(status, note)
        if status == "connected":
            self.tray.set_status("Ready")
            self.overlay.set_state("Idle")
        elif status == "unreachable":
            self.tray.set_status("Error", note)
            self.overlay.set_state("Error", note)
        else:
            self.tray.set_status("Off", note)

    def _on_label(self, label: str, detail: str) -> None:
        self.popover.set_activity_label(label)
        self.tray.set_status(label, detail)
        self.overlay.set_state(label, detail)
        if label in ("Idle", "Done"):
            self.overlay.set_preview(0.0, 0.0, False)

    def _on_error(self, code: str, msg: str) -> None:
        self.overlay.set_state("Error", msg or code)
        self.tray.set_status("Error", msg or code)
        self.popover.show_error(msg or code)
        QTimer.singleShot(4500, self._clear_transient_error)

    def _clear_transient_error(self) -> None:
        if self.overlay.state == "Error":
            self.overlay.set_state("Idle")
            self.tray.set_status("Ready")

    def _on_confirm_req(self, data: dict) -> None:
        cid = str(data.get("confirm_id", ""))
        summary = str(data.get("summary", "Confirm action?"))
        countdown = min(float(self.cfg.countdown_s), float(data.get("countdown_s", self.cfg.countdown_s)))
        self.overlay.show_confirm(cid, summary, countdown)

    def _on_point(self, sx: float, sy: float, label: str) -> None:
        self.overlay.set_preview(sx, sy, True)
        if label:
            self.overlay.show_bubble(label, 5.0)

    def _on_mic_level(self, lvl: float) -> None:
        self.overlay.mic_level = lvl

    def _on_listening(self, active: bool) -> None:
        self.popover.set_listening(active)
        if not self.session.always_listening_active:
            self.overlay.set_state("Listening" if active else "Thinking")

    def _on_live_state(self, data: dict) -> None:
        on = bool(data.get("on"))
        self.popover.set_live(on)
        err = data.get("error")
        if not on and err:
            self.session.stop_listening(submit=False)
            self._on_error("live_error", str(err))

    def _on_live_transcript(self, data: dict) -> None:
        if data.get("role") == "agent" and data.get("text"):
            self.overlay.show_bubble(str(data["text"]), 4.0)

    def _on_stopped(self, reason: str) -> None:
        self.overlay.set_state("Paused", reason)
        self.overlay.show_bubble(reason, 3.0)
        self.tray.set_status("Paused", reason)

    def _on_ask_submitted(self, text: str) -> None:
        self.popover.hide()
        self.session.send_text(text)

    def _toggle_mic(self) -> None:
        if self.session._live_on or self.session._live_pending:
            self.session.toggle_live(False)
            return
        if self.session._mic and self.session._mic.active:
            self.session._rearm_blocked = True
            if self.session.always_listening_active:
                self.session._user_mic_paused = True
                self.session.stop_listening(submit=False)
            else:
                self.session.stop_listening(submit=True)
        else:
            self.popover.hide()
            self.session._user_mic_paused = False
            if self.session._is_drive_always_on():
                self.session.start_listening(always_on=True)
            else:
                self.session.start_listening(auto_stop_vad=True)

    def _change_mode(self, mode: str) -> None:
        self.cfg.mode = mode
        self.cfg.save()
        self.popover.refresh_from_config()
        self.session.connect_session(force_restart_brain=False)

    def _banner_action(self) -> None:
        if self.session._ws and self.session._ws.connected:
            self._show_settings()
        else:
            self.session.connect_session(force_restart_brain=False)

    def _show_settings(self) -> None:
        self.popover.hide()
        self.settings.show()
        self.settings.raise_()
        self.settings.activateWindow()

    def _show_history(self) -> None:
        self.popover.hide()
        self.history.refresh()
        self.history.show()
        self.history.raise_()
        self.history.activateWindow()

    def _rerun_onboarding(self) -> None:
        self.settings.hide()
        self.onboarding.show()
        self.onboarding.raise_()

    def _on_config_applied(self, restart_brain: bool) -> None:
        self.overlay.visible = self.cfg.show_buddy
        self.overlay.follow_cursor = self.cfg.follow_cursor
        self.overlay.set_capture_visibility(
            self.cfg.drawing_on and self.cfg.drawings_visible and self.cfg.capture_scope == "screen"
        )
        self.session.refresh_speaker()
        self.session.update_hooks_config()
        self.popover.refresh_from_config()
        self.session.connect_session(force_restart_brain=restart_brain)

    def _on_onboarding_done(self, run_dry_test: bool) -> None:
        self.popover.refresh_from_config()
        self.session.refresh_speaker()
        self.session.connect_session(force_restart_brain=True)
        if run_dry_test:
            QTimer.singleShot(2200, lambda: self.session.send_text("hi"))

    def _quit(self) -> None:
        self.overlay.shutdown()
        self.session.shutdown()
        QApplication.quit()


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(APP_STYLESHEET)
    _winflow = WinflowApp()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
