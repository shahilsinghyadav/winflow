"""Winflow visual design tokens (Purple -> Blue -> Pink Siri gradient) and Qt stylesheets."""

from __future__ import annotations

from PySide6.QtGui import QColor


class Palette:
    BG = "#0D0F17"
    SURFACE = "#141824"
    SURFACE_ELEVATED = "#1D2333"
    SURFACE_SUNKEN = "#090B11"
    BORDER = "#2A3248"
    INK = "#F8FAFC"
    INK2 = "#94A3B8"
    INK3 = "#64748B"

    # Siri-inspired Purple -> Blue -> Pink gradient stops
    PURPLE = "#8B5CF6"
    PURPLE_BRIGHT = "#A855F7"
    BLUE = "#3B82F6"
    CYAN = "#38BDF8"
    PINK = "#EC4899"

    # Primary accent aliases
    CANOPY = PURPLE_BRIGHT
    CANOPY_DARK = PURPLE
    SKY = BLUE
    HOLD = "#F59E0B"
    CUTAWAY = "#EF4444"
    LANDED = "#A855F7"

    GRADIENT_CSS = "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #8B5CF6, stop:0.5 #3B82F6, stop:1 #EC4899)"
    GRADIENT_HOVER_CSS = "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #A855F7, stop:0.5 #60A5FA, stop:1 #F472B6)"


DRAW_COLOR_MAP: dict[str, str] = {
    "red": "#EF4444",
    "orange": "#F97316",
    "yellow": "#EAB308",
    "green": "#22C55E",
    "mint": "#34D399",
    "teal": "#14B8A6",
    "cyan": "#06B6D4",
    "blue": "#3B82F6",
    "indigo": "#6366F1",
    "purple": "#A855F7",
    "pink": "#EC4899",
    "brown": "#A16207",
    "gray": "#94A3B8",
    "white": "#F8FAFC",
    "black": "#0F172A",
}


def resolve_draw_color(name: str | None, default: str = Palette.PURPLE_BRIGHT) -> QColor:
    if not name:
        return QColor(default)
    s = name.strip().lower()
    if s in DRAW_COLOR_MAP:
        return QColor(DRAW_COLOR_MAP[s])
    if s.startswith("#") and len(s) in (7, 9):
        if len(s) == 9:
            return QColor(f"#{s[7:9]}{s[1:7]}")
        return QColor(s)
    return QColor(default)


APP_STYLESHEET = f"""
QWidget {{
    background-color: {Palette.BG};
    color: {Palette.INK};
    font-family: "Segoe UI Variable", "Segoe UI", sans-serif;
    font-size: 13px;
}}
QFrame#Card, QGroupBox {{
    background-color: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: 10px;
}}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox {{
    background-color: {Palette.SURFACE_SUNKEN};
    color: {Palette.INK};
    border: 1px solid {Palette.BORDER};
    border-radius: 7px;
    padding: 6px 10px;
}}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus {{
    border: 1px solid {Palette.PURPLE_BRIGHT};
}}
QPushButton {{
    background-color: {Palette.SURFACE_ELEVATED};
    color: {Palette.INK};
    border: 1px solid {Palette.BORDER};
    border-radius: 7px;
    padding: 6px 12px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: #273046;
}}
QPushButton#PrimaryBtn {{
    background: {Palette.GRADIENT_CSS};
    color: #FFFFFF;
    border: none;
    font-weight: 600;
}}
QPushButton#PrimaryBtn:hover {{
    background: {Palette.GRADIENT_HOVER_CSS};
}}
QPushButton#DangerBtn {{
    background-color: {Palette.CUTAWAY};
    color: white;
    border: none;
    font-weight: 600;
}}
QPushButton#ModeBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    padding: 5px 8px;
    color: {Palette.INK2};
}}
QPushButton#ModeBtn:checked {{
    background: {Palette.GRADIENT_CSS};
    color: #FFFFFF;
    font-weight: 600;
}}
QListWidget {{
    background-color: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: 8px;
    outline: none;
}}
QListWidget::item {{
    padding: 7px 10px;
    border-radius: 6px;
}}
QListWidget::item:selected {{
    background-color: {Palette.SURFACE_ELEVATED};
    color: {Palette.PINK};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {Palette.BORDER};
    background-color: {Palette.SURFACE_SUNKEN};
}}
QCheckBox::indicator:checked {{
    background: {Palette.GRADIENT_CSS};
    border-color: {Palette.PURPLE_BRIGHT};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
}}
QScrollBar::handle:vertical {{
    background: {Palette.BORDER};
    border-radius: 4px;
}}
"""
