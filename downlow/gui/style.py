"""Shared colors, popup handling and control styling for the desktop client."""
import os

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFontDatabase, QPainter, QPalette, QScreen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QLabel, QListView, QPushButton, QSizePolicy, QStyle,
    QStyleOptionButton, QWidget,
)

from .icons import MUTED, icon, icon_size

CANVAS = "#0D1117"
SURFACE = "#161B22"
BORDER = "#30363D"
ACCENT = "#3FB950"
DANGER = "#FF7B80"
AMBER = "#E3B341"


class Button(QPushButton):
    def __init__(self, text: str, symbol: str = "", *, role: str = "", color: str = MUTED):
        super().__init__(text)
        if role:
            self.setObjectName(role)
        if symbol:
            self.setIcon(icon(symbol, color))
            self.setIconSize(icon_size(16))
        self.setCursor(Qt.CursorShape.PointingHandCursor)


class CheckBox(QCheckBox):
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.isChecked():
            option = QStyleOptionButton()
            self.initStyleOption(option)
            rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
            with QPainter(self) as painter:
                icon("check", "#FFFFFF").paint(painter, rect.adjusted(1, 1, -1, -1))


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


_MOUSE_BUTTONS = (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseButtonRelease)


class _PopupGuard(QObject):
    """Catch compositor replays, even if a dialog's popup covered the main window."""

    def __init__(self, combo: QComboBox):
        super().__init__(combo)
        self._rect = QRect()
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self.clear)

    def arm(self, popup: QWidget) -> None:
        self._rect = QRect(popup.mapToGlobal(QPoint()), popup.size())
        QApplication.instance().installEventFilter(self)
        self._expiry.start(150)

    def clear(self) -> None:
        if not self._rect.isNull():
            QApplication.instance().removeEventFilter(self)
            self._expiry.stop()
            self._rect = QRect()

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind in _MOUSE_BUTTONS:
            point = event.globalPosition().toPoint()
        elif kind == QEvent.Type.FocusIn and event.reason() == Qt.FocusReason.MouseFocusReason:
            # Qt can assign mouse focus before dispatching the widget's press.
            point = QCursor.pos()
        else:
            return False
        if not self._rect.contains(point) or QApplication.activePopupWidget() is not None:
            return False
        combo = self.parent()
        if not combo.isVisible() or not combo.isEnabled():
            return False
        if watched is combo or (isinstance(watched, QWidget) and combo.isAncestorOf(watched)):
            return False
        event.accept()
        combo.setFocus(Qt.FocusReason.PopupFocusReason)
        return True


class ComboBox(QComboBox):
    """Keep the popup mapped until its viewport has consumed the full gesture."""

    def __init__(self):
        super().__init__()
        view = QListView(self)
        self._viewport = view.viewport()
        self.setView(view)
        view.setMouseTracking(True)
        for widget in (view, self._viewport):
            widget.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        view.entered.connect(view.setCurrentIndex)
        self._guard = _PopupGuard(self)
        self._pressed_row = -1
        self._opening_point: QPoint | None = None
        self._closing = False

    def showPopup(self) -> None:
        self._guard.clear()
        self._pressed_row = -1
        self._opening_point = None
        self._closing = False
        popup = self.view().window()
        if popup.windowType() == Qt.WindowType.Popup:
            popup.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
            popup.setFixedWidth(self.width())
        self.setFocus(Qt.FocusReason.PopupFocusReason)
        super().showPopup()
        # Run before Qt's own combo container, including after a style change.
        self._viewport.installEventFilter(self)

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.view().isVisible():
            self._opening_point = event.globalPosition().toPoint()

    def mouseReleaseEvent(self, event) -> None:
        self._opening_point = None
        super().mouseReleaseEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if event.type() not in _MOUSE_BUTTONS or watched is not self._viewport:
            return super().eventFilter(watched, event)

        event.accept()
        if event.button() != Qt.MouseButton.LeftButton or self._closing:
            return True
        index = self.view().indexAt(event.position().toPoint())
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        selectable = index.isValid() and index.flags() & flags == flags
        if event.type() != QEvent.Type.MouseButtonRelease:
            self._opening_point = None
            self._pressed_row = index.row() if selectable else -1
            if selectable:
                self.view().setCurrentIndex(index)
            return True

        # A drag from the combo into the list is valid. The release from just
        # opening the popup over the pointer must leave it open.
        start, self._opening_point = self._opening_point, None
        pressed, self._pressed_row = self._pressed_row, -1
        dragged = start is not None and (
            event.globalPosition().toPoint() - start
        ).manhattanLength() >= QApplication.startDragDistance()
        if not selectable or (pressed < 0 and not dragged):
            return True

        self._closing = True
        row = index.row()
        if row != self.currentIndex():
            self.setCurrentIndex(row)
        elif self.isEditable():
            self.setEditText(self.itemText(row))
        self.activated.emit(row)
        self.textActivated.emit(self.currentText())
        QTimer.singleShot(0, self, self.hidePopup)
        return True

    def hidePopup(self) -> None:
        popup = self.view().window()
        opened = popup.windowType() == Qt.WindowType.Popup and popup.isVisible()
        if opened:
            popup.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
            if self._closing:
                self._guard.arm(popup)
        self._closing = False
        super().hidePopup()
        if opened and self.isVisible() and self.isEnabled():
            self.setFocus(Qt.FocusReason.PopupFocusReason)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        size = icon_size(16).width()
        with QPainter(self) as painter:
            arrow = icon("chevron", MUTED if self.isEnabled() else "#77828F")
            arrow.paint(painter, self.width() - round(1.6 * size), (self.height() - size) // 2, size, size)


def _logical_scale(ui_scale: str, screen: QScreen | None) -> float:
    if "QT_SCALE_FACTOR" in os.environ:
        return 1.0
    if ui_scale != "auto":
        target = int(ui_scale) / 100
        if screen and QApplication.platformName() == "windows":
            # The OS already scales logical pixels. Only add the remaining zoom.
            return max(1.0, target / screen.devicePixelRatio())
        return target
    if screen and screen.devicePixelRatio() <= 1.05:
        width = screen.geometry().width()
        return 1.2 if width >= 3200 else 16 / 15 if width >= 2400 else 1.0
    return 1.0


def apply_theme(window: QWidget, *, ui_scale: str) -> float:
    """Apply the preference exactly once, through Qt or through logical widget sizes."""
    scale = _logical_scale(ui_scale, window.screen())
    font = QApplication.font()
    font.setPixelSize(round(15 * scale))
    QApplication.setFont(font)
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
    sizes = {
        "small": 13, "caption": 12, "heading": 18, "title": 26, "brand": 21,
        "height": 38, "compact": 28, "padding": 11, "indicator": 16,
        "item": 7, "dropdown": 24, "right": 12,
        "subtitle_height": 42, "subtitle_padding": 14, "subtitle_item": 10,
    }
    pixels = {name: round(value * scale) for name, value in sizes.items()}
    window.setStyleSheet(_STYLE % {**pixels, "body": font.pixelSize(), "mono": fixed.family()})
    return scale


_STYLE = """
QWidget { color: #E6EDF3; }
QWidget:disabled { color: #77828F; }
QMainWindow, QDialog { background: #0D1117; }
QFrame#rail { background: #11161D; border-right: 1px solid #262D36; }
QFrame#panel, QFrame#group {
    background: #161B22; border: 1px solid #30363D; border-radius: 12px;
}
QFrame#empty { background: #10151C; border: 1px dashed #30363D; border-radius: 12px; }
QLabel { background: transparent; }
QLabel#brand { font-size: %(brand)dpx; font-weight: 700; color: #F0F6FC; }
QLabel#title { font-size: %(title)dpx; color: #F0F6FC; font-weight: 650; }
QLabel#heading { font-size: %(heading)dpx; font-weight: 600; }
QLabel#section { font-weight: 600; }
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
QLineEdit, QComboBox, QPushButton, QPlainTextEdit {
    background: #21262D; border: 1px solid #363E48; border-radius: 7px;
    padding: 0 %(padding)dpx; min-height: %(height)dpx;
}
QLineEdit#source { background: #0D1117; }
QPlainTextEdit { padding: 10px; }
QPushButton { font-weight: 500; }
QPushButton#nav {
    background: transparent; color: #AAB4BF; border-color: transparent;
    text-align: left; padding: 0 %(padding)dpx; min-height: %(height)dpx;
}
QPushButton#nav:checked { background: #163223; color: #65D979; font-weight: 600; }
QPushButton#nav[compact="true"] { text-align: center; padding: 0; }
QComboBox { padding-right: %(right)dpx; }
QComboBox#subtitles { min-height: %(subtitle_height)dpx; padding: 0 %(subtitle_padding)dpx; }
QComboBox#subtitles:disabled { color: #AAB4BF; }
QComboBox QLineEdit { border: none; padding: 0; background: transparent; }
QComboBox::drop-down { width: %(dropdown)dpx; border: none; background: transparent; }
QComboBox::down-arrow { image: none; width: 0; height: 0; }
QComboBox QAbstractItemView {
    background-color: #161B22; color: #C9D1D9; border: 1px solid #30363D;
    selection-background-color: #1F3A2C; selection-color: #FFFFFF;
    font-size: %(body)dpx; outline: 0;
}
QComboBox QAbstractItemView::item {
    background-color: #161B22; color: #C9D1D9; padding: %(item)dpx %(padding)dpx;
}
QComboBox#subtitles QAbstractItemView::item {
    padding: %(subtitle_item)dpx %(subtitle_padding)dpx;
}
QComboBox QAbstractItemView::item:enabled:hover, QComboBox QAbstractItemView::item:enabled:selected {
    background-color: #1F3A2C; color: #FFFFFF;
}
QComboBox QAbstractItemView::item:disabled { color: #77828F; background-color: #161B22; }
QLineEdit:hover, QComboBox:hover, QPushButton:hover { border-color: #586270; }
QPushButton:pressed { background: #161B22; }
QPushButton#primary { background: #2EA043; color: #FFFFFF; font-weight: 600; border-color: #3FB950; }
QPushButton#primary:pressed { background: #238636; }
QPushButton#quiet, QPushButton#action, QPushButton#cancel {
    min-height: %(compact)dpx; padding: 0 %(padding)dpx; color: #CED6DF; font-size: %(small)dpx;
}
QPushButton#quiet { border-color: transparent; background: transparent; color: #AAB4BF; }
QPushButton#action, QPushButton#cancel { background: #21262D; }
QPushButton#cancel:hover { color: #FF858B; border-color: #A54A52; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QPushButton#nav:focus, QPushButton#quiet:focus {
    border: 1px solid #3FB950;
}
QPushButton#primary:focus { border-color: #AAEDB2; }
QPushButton:disabled, QComboBox:disabled {
    color: #77828F; border-color: #30363D; background: #191E24;
}
QPushButton#quiet:disabled { color: #64707D; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: %(indicator)dpx; height: %(indicator)dpx; }
QCheckBox::indicator:unchecked {
    background: #0D1117; border: 1px solid #667381; border-radius: 4px;
}
QCheckBox::indicator:unchecked:hover { border-color: #3FB950; }
QCheckBox::indicator:checked { background: #238636; border: 1px solid #3FB950; border-radius: 4px; }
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
