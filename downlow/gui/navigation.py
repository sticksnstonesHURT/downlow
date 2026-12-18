"""A responsive navigation rail and a short fade between workspaces."""
from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt
from PySide6.QtWidgets import (
    QFrame, QGraphicsOpacityEffect, QHBoxLayout, QStackedWidget, QVBoxLayout,
)

from .style import ACCENT, MUTED, Button, icon, label


class Rail(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("rail")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 22, 12, 16)
        layout.setSpacing(6)
        brand = QHBoxLayout()
        brand.setSpacing(9)
        logo = label("", "logo")
        logo.setFixedSize(33, 33)
        logo.setPixmap(icon("download", "#FFFFFF").pixmap(22, 22))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.name = label("Downlow", "brand")
        brand.addWidget(logo)
        brand.addWidget(self.name)
        layout.addLayout(brand)
        layout.addSpacing(22)
        self.downloads = Button("Downloads", role="nav")
        self.settings = Button("Settings", role="nav")
        for button, symbol in ((self.downloads, "queue"), (self.settings, "settings")):
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setAccessibleName(button.text())
            button.setToolTip(button.text())
            button.setIconSize(QSize(19, 19))
            button.setIcon(icon(symbol))
            button.toggled.connect(
                lambda checked, b=button, s=symbol: b.setIcon(icon(s, ACCENT if checked else MUTED))
            )
            layout.addWidget(button)
        layout.addStretch()
        self.downloads.setChecked(True)
        self._compact = None
        self.set_compact(False)

    def set_compact(self, compact: bool) -> None:
        if self._compact == compact:
            return
        self._compact = compact
        self.setFixedWidth(70 if compact else 178)
        self.name.setVisible(not compact)
        for button in (self.downloads, self.settings):
            button.setText("" if compact else button.accessibleName())
            button.setProperty("compact", compact)
            button.style().unpolish(button)
            button.style().polish(button)


class Workspace(QStackedWidget):
    def __init__(self):
        super().__init__()
        # Fade a canvas-colored overlay rather than nesting graphics effects
        # around the independently animated cards on the current page.
        self._cover = QFrame(self)
        self._cover.setObjectName("canvas")
        self._cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._cover.hide()
        opacity = QGraphicsOpacityEffect(self._cover)
        self._cover.setGraphicsEffect(opacity)
        self.fade = QPropertyAnimation(opacity, b"opacity", self)
        self.fade.setStartValue(0.95)
        self.fade.setEndValue(0.0)
        self.fade.setDuration(180)
        self.fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.fade.finished.connect(self._cover.hide)

    def navigate(self, page) -> None:
        if self.currentWidget() is page:
            return
        self.fade.stop()
        self.setCurrentWidget(page)
        self._cover.setGeometry(self.rect())
        self._cover.raise_()
        self._cover.show()
        self.fade.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._cover.isVisible():
            self._cover.setGeometry(self.rect())
