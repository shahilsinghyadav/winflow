"""Native Winflow test fixture app: Name input, Password field (IsPassword), Search button, Result label."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget


class FixtureWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Winflow Fixture")
        self.resize(420, 220)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.name_edit = QLineEdit()
        self.name_edit.setAccessibleName("Search Name")
        self.name_edit.setPlaceholderText("Enter a name...")
        form.addRow("Name", self.name_edit)

        self.secret_edit = QLineEdit("TOP_SECRET_FIXTURE_TOKEN_987")
        self.secret_edit.setAccessibleName("Password")
        self.secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Password", self.secret_edit)

        lay.addLayout(form)

        self.search_btn = QPushButton("Search")
        self.search_btn.setAccessibleName("Search")
        self.search_btn.clicked.connect(self._on_search)
        lay.addWidget(self.search_btn)

        self.result_lbl = QLabel("Idle")
        lay.addWidget(self.result_lbl)

    def _on_search(self) -> None:
        q = self.name_edit.text().strip()
        txt = f"Results for {q}" if q else "Results for empty"
        self.result_lbl.setText(txt)
        self.result_lbl.setAccessibleName(txt)


def main() -> int:
    app = QApplication(sys.argv)
    w = FixtureWindow()
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
