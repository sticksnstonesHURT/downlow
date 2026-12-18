"""Responsive navigation rail."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout

from .style import ACCENT, MUTED, Button, icon, label


class Rail(QFrame):
    def __init__(self, scale: float = 1.0):
        super().__init__()
        self._scale = scale
        self.setObjectName("rail")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 22, 12, 16)
        layout.setSpacing(6)
        brand = QHBoxLayout()
        brand.setSpacing(9)
        logo = label("", "logo")
        logo.setFixedSize(QSize(33, 33) * scale)
        logo.setPixmap(icon("download", "#FFFFFF").pixmap(QSize(22, 22) * scale))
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
            button.setIconSize(QSize(19, 19) * scale)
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
        self.setFixedWidth(round((70 if compact else 178) * self._scale))
        self.name.setVisible(not compact)
        for button in (self.downloads, self.settings):
            button.setText("" if compact else button.accessibleName())
            button.setProperty("compact", compact)
            button.style().unpolish(button)
            button.style().polish(button)
