"""Keep choices anchored inside the window on Windows, X11 and Wayland."""
from PySide6.QtCore import QEvent, QModelIndex, QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QPainter
from PySide6.QtWidgets import QApplication, QComboBox, QListView, QWidget

from .icons import MUTED, icon, icon_size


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


class _InlineList(QListView):
    """A normal keyboard-accessible list, clipped to the active window."""

    def __init__(self, field: "Choice"):
        super().__init__(field.window())
        self.field = field
        self.setObjectName("frostMenu")
        self.setAccessibleName(field.accessibleName())
        self.setModel(field.model())
        self.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.entered.connect(self.setCurrentIndex)
        for widget in (self, self.viewport()):
            widget.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        # clicked fires on release, including a click on the current option.
        self.clicked.connect(self._select)
        self._pending = False

    def present(self) -> None:
        field, window = self.field, self.window()
        self._pending = False
        self.ensurePolished()
        row_height = max(1, self.sizeHintForRow(0))
        height = row_height * min(field.count(), field.maxVisibleItems()) + self.frameWidth() * 2
        pos = field.mapTo(window, QPoint())
        below = pos.y() + field.height()
        free = window.height() - below
        above = height > free and pos.y() > free
        height = min(height, pos.y() if above else free)
        self.setGeometry(pos.x(), pos.y() - height if above else below, field.width(), height)
        index = field.model().index(field.currentIndex(), 0)
        self.setCurrentIndex(index)
        self.show()
        self.raise_()
        self.scrollTo(index)
        self.setFocus(Qt.FocusReason.PopupFocusReason)
        QApplication.instance().installEventFilter(self)

    def _select(self, index: QModelIndex) -> None:
        if self._pending or not index.isValid() or not index.flags() & Qt.ItemFlag.ItemIsEnabled:
            return
        self._pending = True
        # The item may change the entire window's scale. Finish the release
        # inside this list before applying any geometry or stylesheet changes.
        row = index.row()
        QTimer.singleShot(0, self, lambda: self.field.commit(row))

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._select(self.currentIndex())
        elif event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_F4):
            self.field.hidePopup()
        else:
            super().keyPressEvent(event)

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.FocusIn) and isinstance(watched, QWidget):
            if watched is not self and not self.isAncestorOf(watched):
                self.hide()
                return watched is self.field and kind == QEvent.Type.MouseButtonPress
        elif kind in (QEvent.Type.WindowDeactivate, QEvent.Type.Resize) and watched is self.window():
            self.field.hidePopup()
        elif kind == QEvent.Type.Hide and watched is self.field:
            self.field.hidePopup()
        return False

    def hideEvent(self, event) -> None:
        QApplication.instance().removeEventFilter(self)
        super().hideEvent(event)


class Choice(QComboBox):
    def __init__(self):
        super().__init__()
        self._guard = _PopupGuard(self)
        self._list: _InlineList | None = None

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        size = icon_size(16).width()
        with QPainter(self) as painter:
            arrow = icon("chevron", MUTED if self.isEnabled() else "#77828F")
            arrow.paint(painter, self.width() - round(1.6 * size), (self.height() - size) // 2, size, size)

    def view(self):
        return self._list if self._list is not None else super().view()

    def showPopup(self) -> None:
        # A native menu can place the current item over the field under the
        # pointer. Keep opening and selecting on the same surface instead.
        if self.count():
            self._guard.clear()
            if self._list is None:
                self._list = _InlineList(self)
            self._list.present()

    def hidePopup(self) -> None:
        if self._list is not None and self._list.isVisible():
            QApplication.instance().removeEventFilter(self._list)
            self.setFocus(Qt.FocusReason.PopupFocusReason)
            self._list.hide()
        super().hidePopup()

    def commit(self, row: int) -> None:
        if self._list is None or not self._list.isVisible():
            return
        self._guard.arm(self._list)
        self.hidePopup()
        if self.currentIndex() != row:
            self.setCurrentIndex(row)
        elif self.isEditable():
            self.setEditText(self.itemText(row))
        self.activated.emit(row)
        self.textActivated.emit(self.currentText())
