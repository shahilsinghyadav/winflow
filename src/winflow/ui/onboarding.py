"""6-step first-run Onboarding Wizard for Winflow."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..audio.mic import list_input_devices
from ..config import PROVIDER_PRESETS, STT_PRESETS, WinflowConfig
from ..credentials import has_api_key, set_api_key
from .theme import Palette


class OnboardingWindow(QWidget):
    """6-step onboarding matching Freefall: Welcome, Windows Check, Voice, Model, Disclosure, Dry Run."""

    completed = Signal(bool)  # run_dry_test: bool

    def __init__(self, cfg: WinflowConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.setWindowTitle("Welcome to Winflow")
        self.setFixedSize(620, 440)
        self._step = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        self._hdr = QLabel("Step 1 of 6")
        self._hdr.setStyleSheet(f"color: {Palette.CANOPY}; font-weight: 600;")
        root.addWidget(self._hdr)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._step_welcome())
        self._stack.addWidget(self._step_windows())
        self._stack.addWidget(self._step_voice())
        self._stack.addWidget(self._step_model())
        self._stack.addWidget(self._step_disclosure())
        self._stack.addWidget(self._step_dryrun())
        root.addWidget(self._stack, 1)

        nav = QHBoxLayout()
        self._back_btn = QPushButton("Back")
        self._back_btn.clicked.connect(self._prev)
        nav.addWidget(self._back_btn)
        nav.addStretch()
        self._next_btn = QPushButton("Continue")
        self._next_btn.setObjectName("PrimaryBtn")
        self._next_btn.clicked.connect(self._next)
        nav.addWidget(self._next_btn)
        root.addLayout(nav)

        self._sync_ui()

    def _step_welcome(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        t = QLabel("Talk, it clicks.")
        t.setStyleSheet("font-size: 22px; font-weight: 700;")
        v.addWidget(t)
        d = QLabel(
            "Winflow is an open-source voice and screen agent for Windows.\n\n"
            "• Background mode (default): acts inside windows via UI Automation while your mouse stays free.\n"
            "• Drive mode: uses real mouse & keyboard with confirmation pills.\n"
            "• Guide mode: draws boxes, arrows, and answer cards on screen without ever clicking.\n"
            "• Esc twice within 1 second stops everything immediately."
        )
        d.setWordWrap(True)
        d.setStyleSheet(f"color: {Palette.INK2}; line-height: 1.4;")
        v.addWidget(d)
        v.addStretch()
        return w

    def _step_windows(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        t = QLabel("Windows Permissions & Safety")
        t.setStyleSheet("font-size: 18px; font-weight: 700;")
        v.addWidget(t)
        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        info = QLabel(
            "• Screen Capture: Uses Windows capture (excluded for Winflow's own overlay).\n"
            "• UI Automation: Reads controls in the active/bound app; password fields are never read.\n"
            "• Input Hooks: Listens for your push-to-talk shortcut and Esc×2 emergency stop.\n\n"
            "Note on Administrator windows: Windows blocks standard apps from sending input or "
            "catching Esc×2 while an elevated (Run as Administrator) window has focus."
        )
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {Palette.INK2}; border: none;")
        cl.addWidget(info)
        v.addWidget(card)
        v.addStretch()
        return w

    def _step_voice(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        t = QLabel("Voice & Spoken Replies")
        t.setStyleSheet("font-size: 18px; font-weight: 700;")
        v.addWidget(t)

        form = QFormLayout()
        self._mic = QComboBox()
        self._mic.addItem("System Default", "")
        for d in list_input_devices():
            self._mic.addItem(d, d)
        form.addRow("Microphone", self._mic)

        self._stt = QComboBox()
        for p in STT_PRESETS:
            self._stt.addItem(p["name"], p["spec"])
        form.addRow("Speech-to-text", self._stt)

        self._speak = QCheckBox("Speak replies out loud (Windows voice, offline)")
        self._speak.setChecked(self.cfg.speak_replies)
        form.addRow(self._speak)
        v.addLayout(form)
        v.addStretch()
        return w

    def _step_model(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        t = QLabel("Pick a Model")
        t.setStyleSheet("font-size: 18px; font-weight: 700;")
        v.addWidget(t)

        form = QFormLayout()
        self._prov = QComboBox()
        for p in PROVIDER_PRESETS:
            self._prov.addItem(p["name"], p["id"])
        idx = self._prov.findData(self.cfg.provider)
        if idx >= 0:
            self._prov.setCurrentIndex(idx)
        self._prov.currentIndexChanged.connect(self._on_prov)
        form.addRow("Provider", self._prov)

        self._model = QLineEdit(self.cfg.model)
        form.addRow("Model", self._model)

        self._key = QLineEdit()
        self._key.setEchoMode(QLineEdit.EchoMode.Password)
        self._key.setPlaceholderText("Paste API key (saved in Windows Credential Manager) or pick Demo")
        form.addRow("API Key", self._key)
        v.addLayout(form)

        demo_btn = QPushButton("Use Demo Model (No Key, Offline)")
        demo_btn.clicked.connect(self._pick_demo)
        v.addWidget(demo_btn)
        v.addStretch()
        return w

    def _on_prov(self) -> None:
        pid = self._prov.currentData()
        preset = next((p for p in PROVIDER_PRESETS if p["id"] == pid), None)
        if preset:
            self._model.setText(preset["default_model"])

    def _pick_demo(self) -> None:
        idx = self._prov.findData("fake")
        if idx >= 0:
            self._prov.setCurrentIndex(idx)
        self._model.setText("demo")
        self._key.clear()

    def _step_disclosure(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        t = QLabel("What Leaves Your Computer")
        t.setStyleSheet("font-size: 18px; font-weight: 700;")
        v.addWidget(t)

        self._disc_lbl = QLabel("")
        self._disc_lbl.setWordWrap(True)
        self._disc_lbl.setStyleSheet(f"color: {Palette.INK2};")
        v.addWidget(self._disc_lbl)

        self._accept_disc = QCheckBox("I understand what Winflow shares with my chosen provider")
        self._accept_disc.setChecked(self.cfg.disclosure_accepted)
        self._accept_disc.toggled.connect(lambda _: self._sync_ui())
        v.addWidget(self._accept_disc)
        v.addStretch()
        return w

    def _step_dryrun(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        t = QLabel("Ready for a Dry Run")
        t.setStyleSheet("font-size: 18px; font-weight: 700;")
        v.addWidget(t)
        d = QLabel(
            f"Winflow starts in Dry-run mode.\n\n"
            f"• Click the tray icon or hold {self.cfg.talk_shortcut} anywhere to talk.\n"
            "• Press Esc once to clear on-screen drawings.\n"
            "• Press Esc twice within 1 second to stop everything.\n\n"
            "Click Finish to launch Winflow and run a harmless dry-run check."
        )
        d.setWordWrap(True)
        d.setStyleSheet(f"color: {Palette.INK2};")
        v.addWidget(d)
        self._run_test = QCheckBox("Run an instant dry-run demo when closing onboarding")
        self._run_test.setChecked(True)
        v.addWidget(self._run_test)
        v.addStretch()
        return w

    def _sync_ui(self) -> None:
        self._stack.setCurrentIndex(self._step)
        self._hdr.setText(f"Step {self._step + 1} of 6")
        self._back_btn.setEnabled(self._step > 0)
        self._next_btn.setText("Finish" if self._step == 5 else "Continue")
        if self._step == 4:
            prov = self._prov.currentData()
            self._disc_lbl.setText(
                f"While Winflow is running, it sends screen frames, your request text/audio, and non-password "
                f"UI element text of the active app to your chosen provider ({prov}:{self._model.text().strip()}).\n\n"
                "• Use Private mode in Settings > Privacy to restrict capture to a single app.\n"
                "• Use Ollama/LM Studio + Parakeet/Whisper on-device to keep everything local.\n"
                "• API keys are stored only in Windows Credential Manager."
            )
            self._next_btn.setEnabled(self._accept_disc.isChecked())
        else:
            self._next_btn.setEnabled(True)

    def _prev(self) -> None:
        if self._step > 0:
            self._step -= 1
            self._sync_ui()

    def _next(self) -> None:
        if self._step < 5:
            self._step += 1
            self._sync_ui()
            return
        # Save onboarding selections
        self.cfg.mic_device = self._mic.currentData() or ""
        self.cfg.stt_spec = self._stt.currentData() or "auto"
        self.cfg.speak_replies = self._speak.isChecked()
        self.cfg.provider = self._prov.currentData() or "fake"
        self.cfg.model = self._model.text().strip()
        if self._key.text().strip():
            set_api_key(self.cfg.provider, self._key.text().strip())
        elif self.cfg.provider not in ("fake", "ollama", "lmstudio", "chatgpt") and not has_api_key(self.cfg.provider):
            # Stay safe if user didn't enter key
            pass
        self.cfg.disclosure_accepted = self._accept_disc.isChecked()
        self.cfg.onboarding_complete = True
        self.cfg.save()
        self.hide()
        self.completed.emit(self._run_test.isChecked())
