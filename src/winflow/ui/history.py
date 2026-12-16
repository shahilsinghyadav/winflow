"""Task History viewer and Saved Routines manager."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..config import load_routines, runs_dir, save_routines


class HistoryWindow(QWidget):
    """Browse past tasks from runs/ and manage or run saved routines."""

    replay_requested = Signal(str)
    run_routine_requested = Signal(str)
    routines_updated = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Winflow History & Saved Routines")
        self.resize(720, 480)

        root = QHBoxLayout(self)
        split = QSplitter()

        # Left: Saved routines
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.addWidget(QLabel("Saved Routines"))
        self._r_list = QListWidget()
        self._r_list.currentRowChanged.connect(self._show_routine)
        ll.addWidget(self._r_list, 1)
        r_btns = QHBoxLayout()
        run_r = QPushButton("Run")
        run_r.setObjectName("PrimaryBtn")
        run_r.clicked.connect(self._run_selected_routine)
        r_btns.addWidget(run_r)
        del_r = QPushButton("Delete")
        del_r.clicked.connect(self._delete_selected_routine)
        r_btns.addWidget(del_r)
        ll.addLayout(r_btns)
        split.addWidget(left)

        # Right: Recent runs & detail
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.addWidget(QLabel("Recent Run Logs"))
        self._h_list = QListWidget()
        self._h_list.currentRowChanged.connect(self._show_run)
        rl.addWidget(self._h_list, 1)
        self._detail = QPlainTextEdit()
        self._detail.setReadOnly(True)
        rl.addWidget(self._detail, 1)
        h_btns = QHBoxLayout()
        ref = QPushButton("Refresh")
        ref.clicked.connect(self.refresh)
        h_btns.addWidget(ref)
        h_btns.addStretch()
        rl.addLayout(h_btns)
        split.addWidget(right)

        root.addWidget(split)
        self._routines: list[dict[str, Any]] = []
        self._run_files: list[Any] = []
        self.refresh()

    def save_candidate(self, plan: dict[str, Any]) -> None:
        default_name = str(plan.get("request", "routine"))[:40]
        name, ok = QInputDialog.getText(self, "Save Routine", "Routine name (run with 'run <name>'):", text=default_name)
        if not ok or not name.strip():
            return
        routines = [r for r in load_routines() if r.get("name") != name.strip()]
        routines.insert(0, {"name": name.strip()[:80], "plan": plan})
        save_routines(routines)
        self.refresh()
        self.routines_updated.emit()

    def refresh(self) -> None:
        self._routines = load_routines()
        self._r_list.clear()
        for r in self._routines:
            self._r_list.addItem(QListWidgetItem(r.get("name", "unnamed")))

        self._h_list.clear()
        rdir = runs_dir()
        files = sorted(rdir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:40]
        self._run_files = files
        for f in files:
            self._h_list.addItem(QListWidgetItem(f.name))

    def _show_routine(self, row: int) -> None:
        if 0 <= row < len(self._routines):
            self._detail.setPlainText(json.dumps(self._routines[row], indent=2))

    def _run_selected_routine(self) -> None:
        row = self._r_list.currentRow()
        if 0 <= row < len(self._routines):
            name = self._routines[row]["name"]
            self.run_routine_requested.emit(f"run {name}")

    def _delete_selected_routine(self) -> None:
        row = self._r_list.currentRow()
        if 0 <= row < len(self._routines):
            del self._routines[row]
            save_routines(self._routines)
            self.refresh()
            self.routines_updated.emit()

    def _show_run(self, row: int) -> None:
        if 0 <= row < len(self._run_files):
            try:
                txt = self._run_files[row].read_text(encoding="utf-8", errors="ignore")
                self._detail.setPlainText(txt[-8000:])
            except Exception as exc:
                self._detail.setPlainText(str(exc))
