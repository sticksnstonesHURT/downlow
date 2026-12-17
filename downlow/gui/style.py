"""Shared colors, line icons and native control styling for the desktop client."""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QWidget

ACCENT = "#65debc"
MUTED = "#a1afbe"
DANGER = "#ff9696"
AMBER = "#eeb76b"

_PATHS = {
    "download": "M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
    "folder": "M2 19V5a1 1 0 0 1 1-1h6l2 3h10a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1ZM2 10h20",
    "link": "M10 14l4-4M8 11l-3 3a4 4 0 0 0 5.7 5.7l3-3M16 13l3-3a4 4 0 0 0-5.7-5.7l-3 3",
    "paste": "M9 5H6a2 2 0 0 0-2 2v13a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1V7a2 2 0 0 0-2-2h-3M9 3h6v4H9zM9 12h6m-6 4h4",
    "inspect": "M17 10a7 7 0 1 0-14 0 7 7 0 1 0 14 0ZM15 15l6 6",
    "plus": "M12 5v14M5 12h14",
    "check": "M5 12l4 4L19 6",
    "missing": "M12 5v9m0 4v1",
    "queue": "M3 6h12M3 12h8m-8 6h8M18 10v10m-4-4 4 4 4-4",
    "settings": "M4 6h4m4 0h8M4 12h9m4 0h3M4 18h4m4 0h8M8 6a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0M8 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
}


def icon(name: str, color: str = MUTED) -> QIcon:
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 24 24">
    <path d="{_PATHS[name]}" fill="none" stroke="{color}" stroke-width="2"
          stroke-linecap="round" stroke-linejoin="round"/></svg>"""
    image = QPixmap()
    image.loadFromData(svg.encode(), "SVG")
    return QIcon(image)


class ElidedLabel(QLabel):
    """Keep the full plain text available to assistive technologies."""

    def paintEvent(self, event) -> None:
        area = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width())
        with QPainter(self) as painter:
            painter.setPen(self.palette().color(self.foregroundRole()))
            painter.drawText(area, self.alignment(), text)


class ComboBox(QComboBox):
    """Leave the native popup and keyboard handling intact."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(MUTED if self.isEnabled() else "#586371"), 1.6))
            painter.translate(self.width() - 17, self.height() // 2)
            painter.drawPolyline(QPolygon([QPoint(-4, -2), QPoint(0, 2), QPoint(4, -2)]))


def apply_theme(window: QWidget) -> None:
    palette = window.palette()
    role = QPalette.ColorRole
    for key, color in {
        role.Window: "#121518", role.WindowText: "#ecf0f5", role.Text: "#ecf0f5",
        role.Button: "#262c33", role.ButtonText: "#ecf0f5", role.Base: "#12161b",
        role.AlternateBase: "#1d232a", role.Highlight: "#28584e", role.HighlightedText: "#ffffff",
        role.PlaceholderText: "#8996a5", role.ToolTipBase: "#242b33", role.ToolTipText: "#ecf0f5",
    }.items():
        palette.setColor(key, QColor(color))
    for key in (role.ButtonText, role.Text, role.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, key, QColor("#788491"))
    QApplication.setPalette(palette)
    window.setStyleSheet(_STYLE)


_STYLE = """
QWidget { font-size: 14px; color: #ecf0f5; }
QWidget:disabled { color: #788491; }
QMainWindow, QDialog { background: #121518; }
QFrame#panel, QFrame#activity {
    background: #1b2026; border: 1px solid #303840; border-radius: 12px;
}
QLabel { background: transparent; }
QLabel#brand { font-size: 23px; font-weight: 700; }
QLabel#logo { background: #65debc; border-radius: 9px; }
QLabel#heading { font-size: 17px; font-weight: 600; }
QLabel#hint, QLabel#field, QLabel#tool { color: #a1afbe; font-size: 13px; }
QLabel#field { font-weight: 500; }
QLabel#error { color: #ff9696; }
QLabel#emptyIcon { background: #213733; border-radius: 27px; }
QLabel#count { color: #b6c2ce; background: #2a3038; border-radius: 10px; padding: 2px 8px; font-size: 12px; }
QLineEdit, QComboBox, QPushButton, QListWidget, QPlainTextEdit {
    background: #12161b; border: 1px solid #37414c; border-radius: 7px;
    padding: 0 11px; min-height: 36px;
}
QLineEdit#source { font-size: 15px; }
QPlainTextEdit { padding: 10px; }
QPushButton { background: #272e36; padding: 0 14px; font-weight: 500; }
QComboBox { padding-right: 16px; }
QComboBox QLineEdit { border: none; padding: 0; background: transparent; }
QComboBox::drop-down { width: 26px; border: none; background: transparent; }
QComboBox QAbstractItemView, QListWidget {
    background: #20262e; color: #ecf0f5; selection-background-color: #31514c;
    selection-color: #ffffff; outline: none;
}
QComboBox QAbstractItemView::item, QListWidget::item { padding: 6px; }
QPushButton:hover, QComboBox:hover { background: #313a44; border-color: #506071; }
QPushButton:pressed { background: #192128; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus { border: 1px solid #65debc; }
QPushButton#primary { background: #65debc; color: #0c2923; font-weight: 600; border-color: #65debc; }
QPushButton#primary:hover { background: #84e8cc; }
QPushButton#primary:pressed { background: #48c8a3; }
QPushButton#subtitle { text-align: left; background: #12161b; }
QPushButton#subtitle:hover { background: #242c33; }
QPushButton#quiet, QPushButton#cancel {
    min-height: 26px; padding: 0 9px; color: #bac6d2; font-size: 13px; background: transparent;
}
QPushButton#quiet { border-color: transparent; }
QWidget#actions QPushButton { min-height: 26px; padding: 0 9px; font-size: 13px; }
QPushButton#quiet:hover, QPushButton#quiet:focus { background: #272e36; color: #ffffff; }
QPushButton#cancel:hover, QPushButton#cancel:focus { color: #ff9696; border-color: #c56262; }
QPushButton:disabled, QPushButton#subtitle:disabled, QPushButton#quiet:disabled, QComboBox:disabled {
    color: #788491; border-color: #303840; background: #191e24;
}
QCheckBox { spacing: 8px; }
QCheckBox::indicator, QListWidget::indicator { width: 16px; height: 16px; }
QCheckBox::indicator:unchecked, QListWidget::indicator:unchecked {
    background: #12161b; border: 1px solid #667686; border-radius: 4px;
}
QCheckBox::indicator:unchecked:hover, QListWidget::indicator:unchecked:hover { border-color: #65debc; }
QTableWidget {
    background: #1b2026; border: none; outline: none;
    selection-background-color: #263c3a; selection-color: #ffffff;
}
QHeaderView::section {
    background: #21272e; border: none; padding: 8px; font-size: 12px;
    font-weight: 600; color: #a1afbe;
}
QTableWidget::item { padding: 6px; border-bottom: 1px solid #2a323a; }
QProgressBar { background: #333e49; border-radius: 3px; border: none; }
QProgressBar::chunk { background: #65debc; border-radius: 3px; }
QScrollBar:vertical { width: 10px; margin: 0; background: #1b2026; }
QScrollBar::handle:vertical { min-height: 22px; background: #44505e; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QStatusBar { background: #191e23; border-top: 1px solid #2b333c; color: #a1afbe; font-size: 13px; }
QStatusBar::item { border: none; }
QToolTip { background: #2a323a; color: #ecf0f5; border: 1px solid #475564; padding: 5px; }
"""
