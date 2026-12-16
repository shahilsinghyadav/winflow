"""Smoke tests instantiating every Winflow Qt window and widget."""

from __future__ import annotations

import sys

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from winflow.config import WinflowConfig
from winflow.ui.history import HistoryWindow
from winflow.ui.onboarding import OnboardingWindow
from winflow.ui.popover import PopoverWindow
from winflow.ui.settings import SettingsWindow
from winflow.ui.tray import WinflowTray


def test_all_ui_windows_instantiate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))

    _app = QApplication.instance() or QApplication(sys.argv)
    cfg = WinflowConfig()

    tray = WinflowTray()
    tray.set_status("Ready")

    pop = PopoverWindow(cfg)
    pop.set_connection_status("connected")
    pop.handle_task_updated({"task_id": 1, "state": "active", "title": "Dry run", "notes": ["Step 1"]})
    pop.handle_task_updated({"task_id": 1, "state": "done", "title": "Dry run", "notes": ["Done"]})

    settings = SettingsWindow(cfg)
    onboarding = OnboardingWindow(cfg)
    history = HistoryWindow()

    pop.close()
    settings.close()
    onboarding.close()
    history.close()
