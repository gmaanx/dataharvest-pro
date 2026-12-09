"""Design tokens, typography helpers, and global Qt stylesheet for DataHarvest Pro."""

from __future__ import annotations

from PySide6.QtGui import QFont


# Roomy-inspired dark-first neutral palette
BG_WINDOW = "#121214"
BG_CARD = "#19191B"
BG_SECONDARY = "#222225"
BG_HOVER = "#2A2A2E"
BG_INPUT = "#161618"

BORDER_SUBTLE = "#27272A"
BORDER_HOVER = "#3F3F46"
BORDER_FOCUS = "#71717A"

TEXT_PRIMARY = "#F4F4F5"
TEXT_SECONDARY = "#A1A1AA"
TEXT_MUTED = "#71717A"

BTN_PRIMARY_BG = "#F4F4F5"
BTN_PRIMARY_HOVER = "#E4E4E7"
BTN_PRIMARY_PRESSED = "#D4D4D8"
BTN_PRIMARY_TEXT = "#18181B"

ACCENT_PROGRESS = "#F4C65E"
ACCENT_AMBER_BG = "#282112"
ACCENT_AMBER_BORDER = "#493A1A"

STATUS_SUCCESS = "#6EE7B7"
STATUS_SUCCESS_BG = "#12261E"
STATUS_SUCCESS_BORDER = "#1F4435"

STATUS_ERROR = "#FCA5A5"
STATUS_ERROR_BG = "#2A1517"
STATUS_ERROR_BORDER = "#522327"

CONTENT_MAX_WIDTH = 760
EXPLORER_MAX_WIDTH = 1060


def make_font(size_px: int, weight: QFont.Weight = QFont.Weight.Normal, tabular: bool = False) -> QFont:
    """Create a crisp Segoe UI font configured with logical pixel sizing."""
    font = QFont("Segoe UI")
    font.setPixelSize(size_px)
    font.setWeight(weight)
    if tabular:
        font.setStyleHint(QFont.StyleHint.SansSerif, QFont.StyleStrategy.PreferAntialias)
    return font


def build_app_stylesheet() -> str:
    """Global stylesheet theming inputs, tables, menus, selection, and thin dark scrollbars."""
    return f"""
    QMainWindow, QDialog {{
        background-color: {BG_WINDOW};
        color: {TEXT_PRIMARY};
        font-family: "Segoe UI";
    }}
    QWidget {{
        color: {TEXT_PRIMARY};
        font-family: "Segoe UI";
        selection-background-color: #3F3F46;
        selection-color: {TEXT_PRIMARY};
    }}
    QLabel {{
        background: transparent;
    }}
    QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
        background-color: {BG_INPUT};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 10px;
        padding: 8px 12px;
        font-size: 13px;
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
        border: 1px solid {BORDER_FOCUS};
    }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{
        color: {TEXT_MUTED};
        background-color: #151517;
    }}
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {BG_CARD};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_SUBTLE};
        selection-background-color: {BG_SECONDARY};
        outline: 0;
        padding: 4px;
    }}
    QCheckBox {{
        spacing: 8px;
        font-size: 13px;
        color: {TEXT_PRIMARY};
        background: transparent;
    }}
    QCheckBox::indicator {{
        width: 17px;
        height: 17px;
        border-radius: 5px;
        border: 1px solid {BORDER_HOVER};
        background-color: {BG_INPUT};
    }}
    QCheckBox::indicator:checked {{
        background-color: {ACCENT_PROGRESS};
        border: 1px solid {ACCENT_PROGRESS};
    }}
    QRadioButton {{
        spacing: 10px;
        font-size: 13.5px;
        color: {TEXT_PRIMARY};
        background: transparent;
        padding: 3px 0px;
    }}
    QRadioButton::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 8px;
        border: 1px solid {BORDER_HOVER};
        background-color: {BG_INPUT};
    }}
    QRadioButton::indicator:checked {{
        background-color: {ACCENT_PROGRESS};
        border: 3px solid {BG_CARD};
    }}
    QTableWidget {{
        background-color: {BG_CARD};
        alternate-background-color: #1C1C1F;
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 12px;
        gridline-color: #222225;
        font-size: 12.5px;
        outline: 0;
    }}
    QTableWidget::item {{
        padding: 7px 10px;
        border-bottom: 1px solid #202023;
    }}
    QTableWidget::item:selected {{
        background-color: {BG_SECONDARY};
        color: {TEXT_PRIMARY};
    }}
    QHeaderView::section {{
        background-color: #161618;
        color: {TEXT_SECONDARY};
        font-size: 12px;
        font-weight: 600;
        padding: 8px 10px;
        border: none;
        border-bottom: 1px solid {BORDER_SUBTLE};
    }}
    QScrollArea, QStackedWidget {{
        background-color: {BG_WINDOW};
        border: none;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {BORDER_SUBTLE};
        min-height: 28px;
        border-radius: 4px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {BORDER_HOVER};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {BORDER_SUBTLE};
        min-width: 28px;
        border-radius: 4px;
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
        width: 0px;
    }}
    QToolTip {{
        background-color: {BG_SECONDARY};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_HOVER};
        padding: 5px 8px;
        border-radius: 6px;
        font-size: 12px;
    }}
    """
