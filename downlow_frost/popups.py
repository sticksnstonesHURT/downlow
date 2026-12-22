"""Keep choices anchored inside the window on Windows, X11 and Wayland."""
from PySide6.QtCore import QEvent, QModelIndex, QPoint, Qt, QTimer
from PySide6.QtWidgets import QApplication, QListView, QWidget

from downlow.gui.style import ComboBox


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


class Choice(ComboBox):
    def __init__(self):
        super().__init__()
        self._list: _InlineList | None = None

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
