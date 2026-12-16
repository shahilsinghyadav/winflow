"""7-pane Settings window for Winflow (General, Voice, Models, Safety, Shortcuts, Privacy, About)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..audio.mic import list_input_devices
from ..audio.stt_models import install_local_stt_model, local_stt_status, remove_local_stt_model
from ..audio.tts import GEMINI_CLOUD_VOICES, OPENAI_CLOUD_VOICES, create_speaker, list_system_voices
from ..config import (
    DECIDER_PRESETS,
    LIVE_PRESETS,
    PROVIDER_PRESETS,
    STT_PRESETS,
    WinflowConfig,
    logs_dir,
    save_memory,
)
from ..credentials import delete_api_key, get_api_key, has_api_key, set_api_key
from ..win32.windows import list_running_apps
from .theme import Palette


class SettingsWindow(QWidget):
    """Comprehensive 7-pane Settings matching Freefall's macOS capabilities."""

    config_applied = Signal(bool)  # restart_brain: bool
    onboarding_requested = Signal()

    download_finished = Signal(bool, str)

    def __init__(self, cfg: WinflowConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.setWindowTitle("Winflow Settings")
        self.resize(780, 560)

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)

        self._nav = QListWidget()
        self._nav.setFixedWidth(170)
        for name in ("General", "Voice", "Models", "Safety", "Shortcuts", "Privacy", "About"):
            self._nav.addItem(name)
        self._nav.currentRowChanged.connect(self._on_tab)
        root.addWidget(self._nav)

        right = QVBoxLayout()
        self._stack = QStackedWidget()
        self._stack.addWidget(self._build_general())
        self._stack.addWidget(self._build_voice())
        self._stack.addWidget(self._build_models())
        self._stack.addWidget(self._build_safety())
        self._stack.addWidget(self._build_shortcuts())
        self._stack.addWidget(self._build_privacy())
        self._stack.addWidget(self._build_about())
        right.addWidget(self._stack, 1)

        foot = QHBoxLayout()
        foot.addStretch()
        save_btn = QPushButton("Save & Apply")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._save_all)
        foot.addWidget(save_btn)
        right.addLayout(foot)
        root.addLayout(right, 1)

        self._nav.setCurrentRow(0)
        self.download_finished.connect(self._on_download_done)

    def _on_tab(self, idx: int) -> None:
        if idx >= 0:
            self._stack.setCurrentIndex(idx)
            if idx == 5:
                self._refresh_apps()

    # ------------------------------------------------------------------ Panes
    def _build_general(self) -> QWidget:
        w = QWidget()
        lay = QFormLayout(w)
        lay.setSpacing(12)

        self._g_mode = QComboBox()
        self._g_mode.addItems(["dry-run", "background", "drive", "guide"])
        self._g_mode.setCurrentText(self.cfg.mode)
        lay.addRow("Default mode", self._g_mode)

        self._g_speed = QSlider(Qt.Orientation.Horizontal)
        self._g_speed.setRange(0, 100)
        self._g_speed.setValue(int(self.cfg.speed * 100))
        lay.addRow("Speed (Careful ↔ Fast)", self._g_speed)

        self._g_buddy = QCheckBox("Show on-screen companion")
        self._g_buddy.setChecked(self.cfg.show_buddy)
        lay.addRow(self._g_buddy)

        self._g_follow = QCheckBox("Follow my cursor when idle")
        self._g_follow.setChecked(self.cfg.follow_cursor)
        lay.addRow(self._g_follow)

        self._g_draw = QCheckBox("Let Winflow draw on my screen (boxes, arrows, answer cards)")
        self._g_draw.setChecked(self.cfg.drawing_on)
        lay.addRow(self._g_draw)

        self._g_draw_vis = QCheckBox("Let the model see its own drawings (off in Private mode)")
        self._g_draw_vis.setChecked(self.cfg.drawings_visible)
        lay.addRow(self._g_draw_vis)

        self._g_autostart_brain = QCheckBox("Start the local brain automatically")
        self._g_autostart_brain.setChecked(self.cfg.auto_start_brain)
        lay.addRow(self._g_autostart_brain)

        self._g_brain_url = QLineEdit(self.cfg.brain_url)
        lay.addRow("Brain WebSocket URL", self._g_brain_url)

        onboard_btn = QPushButton("Run Onboarding Again")
        onboard_btn.clicked.connect(self.onboarding_requested.emit)
        lay.addRow("First-run setup", onboard_btn)
        return w

    def _build_voice(self) -> QWidget:
        w = QWidget()
        lay = QFormLayout(w)
        lay.setSpacing(12)

        self._v_mic = QComboBox()
        self._v_mic.addItem("System Default", "")
        for d in list_input_devices():
            self._v_mic.addItem(d, d)
        idx = self._v_mic.findData(self.cfg.mic_device)
        if idx >= 0:
            self._v_mic.setCurrentIndex(idx)
        lay.addRow("Microphone", self._v_mic)

        self._v_stt = QComboBox()
        for p in STT_PRESETS:
            self._v_stt.addItem(p["name"], p["spec"])
        sidx = self._v_stt.findData(self.cfg.stt_spec)
        if sidx >= 0:
            self._v_stt.setCurrentIndex(sidx)
        self._v_stt.currentIndexChanged.connect(self._update_stt_status)
        lay.addRow("Speech-to-text", self._v_stt)

        stt_row = QHBoxLayout()
        self._v_stt_status = QLabel("")
        self._v_stt_status.setStyleSheet(f"color: {Palette.INK2}; font-size: 12px;")
        stt_row.addWidget(self._v_stt_status, 1)
        self._v_stt_install = QPushButton("Download")
        self._v_stt_install.clicked.connect(self._install_stt)
        stt_row.addWidget(self._v_stt_install)
        self._v_stt_remove = QPushButton("Remove")
        self._v_stt_remove.clicked.connect(self._remove_stt)
        stt_row.addWidget(self._v_stt_remove)
        lay.addRow("Local speech model", stt_row)

        self._v_lang = QLineEdit(self.cfg.stt_language)
        self._v_lang.setPlaceholderText("Auto (or ISO code: en, es, fr, de, hi, ja...)")
        lay.addRow("Spoken language", self._v_lang)

        self._v_speak = QCheckBox("Speak replies out loud (voice.out)")
        self._v_speak.setChecked(self.cfg.speak_replies)
        lay.addRow(self._v_speak)

        self._v_tts_engine = QComboBox()
        self._v_tts_engine.addItem("Windows System Voice (Offline)", "system")
        self._v_tts_engine.addItem("Google AI Studio Gemini TTS (HD, Gemini Key)", "gemini")
        self._v_tts_engine.addItem("OpenAI Streaming Voice (gpt-4o-mini-tts)", "openai")
        eidx = self._v_tts_engine.findData(self.cfg.tts_engine)
        if eidx >= 0:
            self._v_tts_engine.setCurrentIndex(eidx)
        self._v_tts_engine.currentIndexChanged.connect(self._refresh_tts_voices)
        lay.addRow("Reply voice engine", self._v_tts_engine)

        voice_row = QHBoxLayout()
        self._v_tts_voice = QComboBox()
        voice_row.addWidget(self._v_tts_voice, 1)
        test_v_btn = QPushButton("Test Voice")
        test_v_btn.clicked.connect(self._test_voice)
        voice_row.addWidget(test_v_btn)
        lay.addRow("Reply voice", voice_row)

        self._v_tts_rate = QSlider(Qt.Orientation.Horizontal)
        self._v_tts_rate.setRange(0, 100)
        self._v_tts_rate.setValue(int(self.cfg.tts_rate * 100))
        lay.addRow("Speech speed", self._v_tts_rate)

        self._v_jarvis_persona = QCheckBox("Jarvis persona (concise spoken confirmations & replies)")
        self._v_jarvis_persona.setChecked(self.cfg.jarvis_persona)
        lay.addRow(self._v_jarvis_persona)

        self._v_jarvis_loop = QCheckBox("Continuous Jarvis listening (re-open mic after finishing a task)")
        self._v_jarvis_loop.setChecked(self.cfg.jarvis_continuous)
        lay.addRow(self._v_jarvis_loop)

        self._test_speaker = None
        self._refresh_tts_voices()
        self._update_stt_status()
        return w

    def _refresh_tts_voices(self) -> None:
        self._v_tts_voice.clear()
        eng = self._v_tts_engine.currentData()
        if eng == "gemini":
            for v in GEMINI_CLOUD_VOICES:
                self._v_tts_voice.addItem(v, v)
        elif eng == "openai":
            for v in OPENAI_CLOUD_VOICES:
                self._v_tts_voice.addItem(v, v)
        else:
            self._v_tts_voice.addItem("System Default", "")
            for v in list_system_voices():
                self._v_tts_voice.addItem(v, v)
        idx = self._v_tts_voice.findData(self.cfg.tts_voice)
        if idx >= 0:
            self._v_tts_voice.setCurrentIndex(idx)

    def _test_voice(self) -> None:
        if self._test_speaker is not None:
            self._test_speaker.stop()
        eng = self._v_tts_engine.currentData() or "system"
        voice = self._v_tts_voice.currentData() or ""
        rate = self._v_tts_rate.value() / 100.0
        self._test_speaker = create_speaker(
            enabled=True,
            engine=eng,
            voice=voice,
            rate=rate,
            openai_key_fn=lambda: get_api_key("openai"),
            gemini_key_fn=lambda: get_api_key("gemini"),
        )
        if self._test_speaker:
            self._test_speaker.speak("At your service. All systems are online and ready.")

    def _update_stt_status(self) -> None:
        spec = self._v_stt.currentData()
        st = local_stt_status(spec)
        self._v_stt_status.setText(st["note"])
        is_dl = spec in ("parakeet:v3", "canary:180m-flash", "whisper:small", "whisper:turbo")
        self._v_stt_install.setVisible(is_dl)
        self._v_stt_remove.setVisible(is_dl)

    def _install_stt(self) -> None:
        spec = self._v_stt.currentData()
        self._v_stt_install.setEnabled(False)
        self._v_stt_status.setText(f"Downloading {spec} (this may take a minute)...")

        def _worker() -> None:
            ok, msg = install_local_stt_model(spec)
            self.download_finished.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_download_done(self, ok: bool, msg: str) -> None:
        self._v_stt_install.setEnabled(True)
        QMessageBox.information(self, "Local Speech Model", msg if ok else f"Error: {msg}")
        self._update_stt_status()

    def _remove_stt(self) -> None:
        spec = self._v_stt.currentData()
        _ok, msg = remove_local_stt_model(spec)
        QMessageBox.information(self, "Local Speech Model", msg)
        self._update_stt_status()

    def _build_models(self) -> QWidget:
        w = QWidget()
        lay = QFormLayout(w)
        lay.setSpacing(12)

        self._m_provider = QComboBox()
        for p in PROVIDER_PRESETS:
            self._m_provider.addItem(p["name"], p["id"])
        idx = self._m_provider.findData(self.cfg.provider)
        if idx >= 0:
            self._m_provider.setCurrentIndex(idx)
        self._m_provider.currentIndexChanged.connect(self._on_provider_changed)
        lay.addRow("Planner provider", self._m_provider)

        self._m_model = QLineEdit(self.cfg.model)
        lay.addRow("Model ID", self._m_model)

        self._m_base_url = QLineEdit(self.cfg.custom_base_url)
        self._m_base_url.setPlaceholderText("Optional (Ollama / LM Studio / OpenAI-compatible URL)")
        lay.addRow("Custom server URL", self._m_base_url)

        key_row = QHBoxLayout()
        self._m_key_edit = QLineEdit()
        self._m_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._m_key_edit.setPlaceholderText("Paste API key (stored in Windows Credential Manager)")
        key_row.addWidget(self._m_key_edit, 1)
        save_k = QPushButton("Save Key")
        save_k.setObjectName("PrimaryBtn")
        save_k.clicked.connect(self._save_key)
        key_row.addWidget(save_k)
        del_k = QPushButton("Clear")
        del_k.clicked.connect(self._delete_key)
        key_row.addWidget(del_k)
        lay.addRow("API Key (Credential Vault)", key_row)

        self._m_key_status = QLabel("")
        self._m_key_status.setStyleSheet(f"color: {Palette.CANOPY}; font-size: 12px;")
        lay.addRow("", self._m_key_status)

        self._m_decider = QComboBox()
        for d in DECIDER_PRESETS:
            self._m_decider.addItem(d["name"], d["spec"])
        didx = self._m_decider.findData(self.cfg.decider)
        if didx >= 0:
            self._m_decider.setCurrentIndex(didx)
        lay.addRow("Fast decision model", self._m_decider)

        self._m_live = QComboBox()
        self._m_live.setEditable(True)
        for lp in LIVE_PRESETS:
            self._m_live.addItem(lp["id"], lp["id"])
        self._m_live.setCurrentText(self.cfg.live_provider)
        lay.addRow("Live realtime model", self._m_live)

        self._refresh_key_badge()
        return w

    def _on_provider_changed(self) -> None:
        pid = self._m_provider.currentData()
        preset = next((p for p in PROVIDER_PRESETS if p["id"] == pid), None)
        if preset:
            self._m_model.setText(preset["default_model"])
        self._refresh_key_badge()

    def _refresh_key_badge(self) -> None:
        pid = self._m_provider.currentData()
        if pid in ("fake", "ollama", "lmstudio", "chatgpt"):
            self._m_key_status.setText("No API key required for this provider.")
        elif has_api_key(pid):
            self._m_key_status.setText(f"Key saved securely in Windows Credential Manager for {pid}.")
        else:
            self._m_key_status.setText(f"No key stored for {pid} yet.")

    def _save_key(self) -> None:
        pid = self._m_provider.currentData()
        val = self._m_key_edit.text().strip()
        if not val:
            return
        set_api_key(pid, val)
        self._m_key_edit.clear()
        self._refresh_key_badge()
        self.config_applied.emit(True)

    def _delete_key(self) -> None:
        pid = self._m_provider.currentData()
        delete_api_key(pid)
        self._refresh_key_badge()
        self.config_applied.emit(True)

    def _build_safety(self) -> QWidget:
        w = QWidget()
        lay = QFormLayout(w)
        lay.setSpacing(12)

        self._s_confirm = QCheckBox("Ask before sending, deleting, paying, or entering credentials")
        self._s_confirm.setChecked(self.cfg.confirm_risky)
        lay.addRow(self._s_confirm)

        self._s_countdown = QSpinBox()
        self._s_countdown.setRange(1, 10)
        self._s_countdown.setSuffix(" s")
        self._s_countdown.setValue(self.cfg.countdown_s)
        lay.addRow("Confirmation countdown", self._s_countdown)

        self._s_drive = QCheckBox("Allow Drive mode (real mouse & keyboard via SendInput)")
        self._s_drive.setChecked(self.cfg.drive_consent)
        lay.addRow(self._s_drive)

        self._s_tol = QComboBox()
        self._s_tol.addItem("Normal (stop on movement)", "normal")
        self._s_tol.addItem("Assistive (ignore minor pointer drift)", "assistive")
        tidx = self._s_tol.findData(self.cfg.pointer_tolerance)
        if tidx >= 0:
            self._s_tol.setCurrentIndex(tidx)
        lay.addRow("Pointer tolerance", self._s_tol)

        note = QLabel("Esc twice within 1 second always stops everything and releases held keys.")
        note.setStyleSheet(f"color: {Palette.INK2};")
        lay.addRow("Emergency stop", note)
        return w

    def _build_shortcuts(self) -> QWidget:
        w = QWidget()
        lay = QFormLayout(w)
        lay.setSpacing(12)

        self._k_talk = QLineEdit(self.cfg.talk_shortcut)
        self._k_talk.setPlaceholderText("ctrl+space or ctrl+shift+space")
        lay.addRow("Push-to-talk shortcut", self._k_talk)

        presets = QHBoxLayout()
        for sc in ("ctrl+space", "ctrl+shift+space", "alt+space"):
            b = QPushButton(sc)
            b.clicked.connect(lambda _c, s=sc: self._k_talk.setText(s))
            presets.addWidget(b)
        lay.addRow("Quick presets", presets)
        return w

    def _build_privacy(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        form = QFormLayout()
        self._p_scope = QComboBox()
        self._p_scope.addItem("Whole screen (Default)", "screen")
        self._p_scope.addItem("Private mode (One app only)", "app")
        pidx = self._p_scope.findData(self.cfg.capture_scope)
        if pidx >= 0:
            self._p_scope.setCurrentIndex(pidx)
        form.addRow("Capture scope", self._p_scope)

        app_row = QHBoxLayout()
        self._p_app = QComboBox()
        self._p_app.setEditable(True)
        self._p_app.setCurrentText(self.cfg.private_target_app)
        app_row.addWidget(self._p_app, 1)
        ref_btn = QPushButton("Refresh")
        ref_btn.clicked.connect(self._refresh_apps)
        app_row.addWidget(ref_btn)
        form.addRow("Private target app", app_row)

        self._p_excluded = QLineEdit(", ".join(self.cfg.excluded_apps))
        self._p_excluded.setPlaceholderText("Comma-separated exe names to black out, e.g. 1Password, KeePass")
        form.addRow("Hide apps from capture", self._p_excluded)

        self._p_notes_on = QCheckBox("Send per-app notes to the planner")
        self._p_notes_on.setChecked(self.cfg.app_notes_enabled)
        form.addRow(self._p_notes_on)

        self._p_mem_on = QCheckBox("Keep session memory context")
        self._p_mem_on.setChecked(self.cfg.memory_enabled)
        form.addRow(self._p_mem_on)
        lay.addLayout(form)

        # Per-app notes editor
        notes_box = QFrame()
        notes_box.setObjectName("Card")
        nlay = QVBoxLayout(notes_box)
        nlay.setContentsMargins(10, 10, 10, 10)
        nlay.addWidget(QLabel("Per-app Notes (saved locally)"))
        nr = QHBoxLayout()
        self._note_app = QLineEdit()
        self._note_app.setPlaceholderText("App name (e.g. Outlook)")
        nr.addWidget(self._note_app, 1)
        self._note_text = QLineEdit()
        self._note_text.setPlaceholderText("Note (e.g. Sign emails with Best, Sam)")
        nr.addWidget(self._note_text, 2)
        add_n = QPushButton("Add Note")
        add_n.clicked.connect(self._add_app_note)
        nr.addWidget(add_n)
        nlay.addLayout(nr)
        self._notes_view = QPlainTextEdit()
        self._notes_view.setReadOnly(True)
        self._notes_view.setMaximumHeight(110)
        nlay.addWidget(self._notes_view)
        lay.addWidget(notes_box)

        clr_mem = QPushButton("Clear Saved Session Memory")
        clr_mem.clicked.connect(lambda: (save_memory(""), QMessageBox.information(self, "Memory", "Cleared.")))
        lay.addWidget(clr_mem, alignment=Qt.AlignmentFlag.AlignLeft)

        self._load_app_notes()
        return w

    def _refresh_apps(self) -> None:
        cur = self._p_app.currentText()
        self._p_app.clear()
        for app in list_running_apps():
            self._p_app.addItem(app)
        self._p_app.setCurrentText(cur)

    def _load_app_notes(self) -> None:
        try:
            from freefall.app_notes import AppNotes

            store = AppNotes.load()
            lines = []
            for app, notes in store.all().items():
                for n in notes:
                    lines.append(f"[{app}] {n}")
            self._notes_view.setPlainText("\n".join(lines) or "No per-app notes yet.")
        except Exception as exc:
            self._notes_view.setPlainText(f"Could not load notes: {exc}")

    def _add_app_note(self) -> None:
        app = self._note_app.text().strip()
        txt = self._note_text.text().strip()
        if not app or not txt:
            return
        try:
            from freefall.app_notes import AppNotes

            store = AppNotes.load()
            store.add(app, txt)
            store.save()
            self._note_text.clear()
            self._load_app_notes()
        except Exception as exc:
            QMessageBox.warning(self, "Per-App Notes", str(exc))

    def _build_about(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)
        lay.addWidget(QLabel("Winflow v0.1.0 — Native Windows Voice & Screen Assistant"))
        btn_row = QHBoxLayout()
        doc_btn = QPushButton("Run System Diagnostics")
        doc_btn.clicked.connect(self._run_doctor)
        btn_row.addWidget(doc_btn)
        log_btn = QPushButton("Open Brain Log Folder")
        log_btn.clicked.connect(lambda: os.startfile(str(logs_dir())))  # type: ignore[attr-defined]
        btn_row.addWidget(log_btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        self._doc_out = QPlainTextEdit()
        self._doc_out.setReadOnly(True)
        lay.addWidget(self._doc_out, 1)
        return w

    def _run_doctor(self) -> None:
        try:
            res = subprocess.run(
                [sys.executable, "-m", "freefall", "doctor"],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._doc_out.setPlainText((res.stdout + "\n" + res.stderr).strip())
        except Exception as exc:
            self._doc_out.setPlainText(str(exc))

    # ------------------------------------------------------------------ Save
    def _save_all(self) -> None:
        brain_dirty = (
            self.cfg.provider != self._m_provider.currentData()
            or self.cfg.model != self._m_model.text().strip()
            or self.cfg.decider != self._m_decider.currentData()
            or self.cfg.stt_spec != self._v_stt.currentData()
            or self.cfg.stt_language != self._v_lang.text().strip()
            or self.cfg.live_provider != self._m_live.currentData()
            or self.cfg.custom_base_url != self._m_base_url.text().strip()
            or self.cfg.brain_url != self._g_brain_url.text().strip()
        )

        self.cfg.mode = self._g_mode.currentText()
        self.cfg.speed = self._g_speed.value() / 100.0
        self.cfg.show_buddy = self._g_buddy.isChecked()
        self.cfg.follow_cursor = self._g_follow.isChecked()
        self.cfg.drawing_on = self._g_draw.isChecked()
        self.cfg.drawings_visible = self._g_draw_vis.isChecked()
        self.cfg.auto_start_brain = self._g_autostart_brain.isChecked()
        self.cfg.brain_url = self._g_brain_url.text().strip() or "ws://127.0.0.1:8765/v1/session"

        self.cfg.mic_device = self._v_mic.currentData() or ""
        self.cfg.stt_spec = self._v_stt.currentData() or "auto"
        self.cfg.stt_language = self._v_lang.text().strip()
        self.cfg.speak_replies = self._v_speak.isChecked()
        self.cfg.tts_engine = self._v_tts_engine.currentData() or "system"
        self.cfg.tts_voice = self._v_tts_voice.currentData() or ""
        self.cfg.tts_rate = self._v_tts_rate.value() / 100.0
        self.cfg.jarvis_persona = self._v_jarvis_persona.isChecked()
        self.cfg.jarvis_continuous = self._v_jarvis_loop.isChecked()

        self.cfg.provider = self._m_provider.currentData()
        self.cfg.model = self._m_model.text().strip()
        self.cfg.custom_base_url = self._m_base_url.text().strip()
        self.cfg.decider = self._m_decider.currentData()
        self.cfg.live_provider = self._m_live.currentText().strip() or LIVE_PRESETS[0]["id"]

        self.cfg.confirm_risky = self._s_confirm.isChecked()
        self.cfg.countdown_s = int(self._s_countdown.value())
        self.cfg.drive_consent = self._s_drive.isChecked()
        self.cfg.pointer_tolerance = self._s_tol.currentData() or "normal"

        self.cfg.talk_shortcut = self._k_talk.text().strip().lower() or "ctrl+space"

        self.cfg.capture_scope = self._p_scope.currentData() or "screen"
        self.cfg.private_target_app = self._p_app.currentText().strip()
        self.cfg.excluded_apps = [x.strip() for x in self._p_excluded.text().split(",") if x.strip()]
        self.cfg.app_notes_enabled = self._p_notes_on.isChecked()
        self.cfg.memory_enabled = self._p_mem_on.isChecked()

        if self.cfg.mode == "drive" and not self.cfg.drive_consent:
            self.cfg.mode = "background"

        if self._test_speaker is not None:
            self._test_speaker.stop()
        self.cfg.save()
        self.config_applied.emit(brain_dirty)
        self.hide()
