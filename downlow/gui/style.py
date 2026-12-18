"""Shared colors, scalable icons and control styling for the desktop client."""
import os
from functools import lru_cache

from PySide6.QtCore import QPoint, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QPushButton, QSizePolicy, QWidget

CANVAS = "#0D1117"
SURFACE = "#161B22"
BORDER = "#30363D"
ACCENT = "#3FB950"
MUTED = "#9DA7B3"
DANGER = "#FF7B80"
AMBER = "#E3B341"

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
    "video": "M3 6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM10 9l5 3-5 3z",
    "audio": "M9 17V5l12-2v12M9 8l12-2M9 17a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0M21 15a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0",
    "retry": "M3 11a9 9 0 1 1 2 7M3 4v7h7",
    "clear": "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
    "display": "M2 4h20v13H2zM12 17v4m-5 0h10",
    "lock": "M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3",
    "stop": "M5 5h14v14H5z",
    "arrow": "M5 19 19 5M6 5h13v13",
}


@lru_cache(maxsize=64)
def icon(name: str, color: str = MUTED) -> QIcon:
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 24 24">
    <path d="{_PATHS[name]}" fill="none" stroke="{color}" stroke-width="2"
          stroke-linecap="round" stroke-linejoin="round"/></svg>"""
    image = QPixmap()
    image.loadFromData(svg.encode(), "SVG")
    return QIcon(image)


class _Highlight:
    """Fade the control's surface while retaining the native focus indicator."""

    def __init__(self, *args):
        super().__init__(*args)
        self._highlighted = False
        self._hover = QVariantAnimation(self)
        self._hover.setDuration(135)
        self._hover.setStartValue(0)
        self._hover.setEndValue(13)
        self._hover.valueChanged.connect(self.update)

    def _highlight(self, active: bool) -> None:
        if active == self._highlighted:
            return
        self._highlighted = active
        direction = QVariantAnimation.Direction
        self._hover.setDirection(direction.Forward if active else direction.Backward)
        self._hover.start()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._highlight(True)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        if not self.hasFocus():
            self._highlight(False)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._highlight(True)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        if not self.underMouse():
            self._highlight(False)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.isEnabled() and self._hover.currentValue():
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, self._hover.currentValue()))
                painter.drawRoundedRect(self.rect(), 7, 7)


class Button(_Highlight, QPushButton):
    def __init__(self, text: str, symbol: str = "", *, role: str = "", color: str = MUTED):
        super().__init__(text)
        if role:
            self.setObjectName(role)
        if symbol:
            self.setIcon(icon(symbol, color))
        self.setCursor(Qt.CursorShape.PointingHandCursor)


class LineEdit(_Highlight, QLineEdit):
    pass


def label(text: str, role: str) -> QLabel:
    widget = QLabel(text)
    widget.setObjectName(role)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    return widget


class ElidedLabel(QLabel):
    """Keep the full plain text available to assistive technologies."""

    def __init__(self, text: str = "", role: str = "hint"):
        super().__init__(text)
        self.setObjectName(role)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event) -> None:
        area = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width())
        with QPainter(self) as painter:
            painter.setPen(self.palette().color(self.foregroundRole()))
            painter.drawText(area, self.alignment(), text)


class ComboBox(_Highlight, QComboBox):
    """Leave the native popup and keyboard handling intact."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(MUTED if self.isEnabled() else "#586371"), 1.6))
            painter.translate(self.width() - 17, self.height() // 2)
            painter.drawPolyline(QPolygon([QPoint(-4, -2), QPoint(0, 2), QPoint(4, -2)]))


def apply_theme(window: QWidget, *, auto_scale: bool) -> int:
    """Apply the desktop palette and return the logical body font size."""
    # Some WSLg displays report a 1x DPR even on a 4K desktop. Adjust only
    # typography and control padding in auto mode, leaving Qt's geometry alone.
    screen = window.screen()
    base = 15
    if auto_scale and "QT_SCALE_FACTOR" not in os.environ and screen and screen.devicePixelRatio() <= 1.05:
        width = screen.geometry().width()
        base = 18 if width >= 3200 else 16 if width >= 2400 else 15
    palette = window.palette()
    role = QPalette.ColorRole
    for key, color in {
        role.Window: CANVAS, role.WindowText: "#F0F6FC", role.Text: "#E6EDF3",
        role.Button: "#21262D", role.ButtonText: "#E6EDF3", role.Base: CANVAS,
        role.AlternateBase: SURFACE, role.Highlight: "#255E36", role.HighlightedText: "#FFFFFF",
        role.PlaceholderText: "#8B949E", role.ToolTipBase: SURFACE, role.ToolTipText: "#E6EDF3",
    }.items():
        palette.setColor(key, QColor(color))
    for key in (role.ButtonText, role.Text, role.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, key, QColor("#77828F"))
    QApplication.setPalette(palette)
    fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    window.setStyleSheet(_STYLE % {
        "base": base, "small": base - 2, "caption": base - 3, "heading": base + 3,
        "title": base + 11, "height": 38 + 2 * (base - 15), "padding": base - 4,
        "mono": fixed.family(),
    })
    return base


_STYLE = """
QWidget { font-size: %(base)dpx; color: #E6EDF3; }
QWidget:disabled { color: #77828F; }
QMainWindow, QDialog, QWidget#canvas { background: #0D1117; }
QFrame#rail { background: #11161D; border-right: 1px solid #262D36; }
QFrame#panel, QFrame#group {
    background: #161B22; border: 1px solid #30363D; border-radius: 12px;
}
QFrame#empty { background: #10151C; border: 1px dashed #30363D; border-radius: 12px; }
QLabel { background: transparent; }
QLabel#brand { font-size: 21px; font-weight: 700; color: #F0F6FC; }
QLabel#logo { background: #2EA043; border-radius: 9px; }
QLabel#title { font-size: %(title)dpx; color: #F0F6FC; font-weight: 650; }
QLabel#heading { font-size: %(heading)dpx; font-weight: 600; }
QLabel#section { font-size: %(base)dpx; font-weight: 600; }
QLabel#media { background: rgba(128, 150, 171, 25); border-radius: 9px; }
QLabel#emptyIcon { background: #172D21; border-radius: 15px; }
QLabel#hint, QLabel#field { color: #9DA7B3; font-size: %(small)dpx; }
QLabel#field { color: #B7C1CB; font-weight: 500; }
QLabel#cardTitle { color: #F0F6FC; font-weight: 600; }
QLabel#error { color: #FF858B; font-size: %(small)dpx; }
QLabel#count, QLabel#badge {
    color: #B7C1CB; background: #21262D; border-radius: 6px;
    padding: 2px 7px; font-size: %(caption)dpx; font-weight: 500;
}
QLabel#count { color: #C9D1D9; border-radius: 9px; padding: 2px 8px; }
QLabel#metric, QLabel#percent, QLabel#size, QLabel#count, QLabel#badge,
QComboBox[numeric="true"], QComboBox[numeric="true"] QLineEdit {
    font-family: "%(mono)s";
}
QLabel#metric, QLabel#size { color: #BCD0C4; font-size: %(small)dpx; }
QLabel#size { color: #A7B2BF; }
QLabel#percent { color: #78E48C; font-weight: 600; }
QLabel#state { padding: 3px 8px; border-radius: 6px; font-size: %(caption)dpx; font-weight: 600; }
QLineEdit, QComboBox, QPushButton, QListWidget, QPlainTextEdit {
    background: #21262D; border: 1px solid #363E48; border-radius: 7px;
    padding: 0 %(padding)dpx; min-height: %(height)dpx;
}
QLineEdit#source { background: #0D1117; }
QLineEdit#folder { background: transparent; color: #B9C3CE; font-size: %(small)dpx; border: none; padding: 0; min-height: 28px; }
QPlainTextEdit { padding: 10px; }
QPushButton { font-weight: 500; }
QPushButton#nav {
    background: transparent; color: #AAB4BF; border-color: transparent;
    text-align: left; padding: 0 10px; min-height: 40px;
}
QPushButton#nav:checked { background: #163223; color: #65D979; font-weight: 600; }
QPushButton#nav[compact="true"] { text-align: center; padding: 0; }
QComboBox { padding-right: 12px; }
QComboBox QLineEdit { border: none; padding: 0; background: transparent; }
QComboBox::drop-down { width: 24px; border: none; background: transparent; }
QComboBox QAbstractItemView, QListWidget {
    background: #21262D; color: #E6EDF3; selection-background-color: #255E36;
    selection-color: #FFFFFF; outline: none;
}
QComboBox QAbstractItemView::item, QListWidget::item { padding: 7px; }
QLineEdit:hover, QComboBox:hover, QPushButton:hover { border-color: #586270; }
QPushButton:pressed { background: #161B22; }
QPushButton#primary { background: #2EA043; color: #FFFFFF; font-weight: 600; border-color: #3FB950; }
QPushButton#primary:pressed { background: #238636; }
QPushButton#subtitle { text-align: left; }
QPushButton#quiet, QPushButton#action, QPushButton#cancel {
    min-height: 28px; padding: 0 9px; color: #CED6DF; font-size: %(small)dpx;
}
QPushButton#quiet { border-color: transparent; background: transparent; color: #AAB4BF; }
QPushButton#action, QPushButton#cancel { background: #21262D; }
QPushButton#cancel:hover { color: #FF858B; border-color: #A54A52; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QPushButton#nav:focus, QPushButton#quiet:focus {
    border: 1px solid #3FB950;
}
QPushButton#primary:focus { border-color: #AAEDB2; }
QPushButton:disabled, QPushButton#subtitle:disabled, QComboBox:disabled {
    color: #77828F; border-color: #30363D; background: #191E24;
}
QPushButton#quiet:disabled { color: #64707D; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator, QListWidget::indicator { width: 16px; height: 16px; }
QCheckBox::indicator:unchecked, QListWidget::indicator:unchecked {
    background: #0D1117; border: 1px solid #667381; border-radius: 4px;
}
QCheckBox::indicator:unchecked:hover, QListWidget::indicator:unchecked:hover { border-color: #3FB950; }
QScrollArea, QScrollArea > QWidget > QWidget { border: none; background: transparent; }
QScrollBar:vertical { width: 8px; margin: 0; background: transparent; }
QScrollBar::handle:vertical { min-height: 22px; background: #39434E; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #586270; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QStatusBar { background: #11161D; border-top: 1px solid #262D36; color: #9DA7B3; font-size: %(small)dpx; }
QStatusBar::item { border: none; }
QFrame#tool { border: 1px solid #30363D; border-radius: 10px; background: #161B22; }
QLabel#toolName { color: #C0CAD4; font-size: %(caption)dpx; }
QToolTip { background: #21262D; color: #ECF0F5; border: 1px solid #475564; padding: 5px; }
"""
