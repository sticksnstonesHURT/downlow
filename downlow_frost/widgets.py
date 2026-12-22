"""Small native controls used by the Frost workspace."""
from html import escape

from PySide6.QtCore import QEvent, QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider,
    QStyle, QStyleOptionButton, QVBoxLayout, QWidget,
)

from .icons import icon
from .popups import Choice
from .theme import MONO, SECONDARY, TEXT, Appearance, bevel, font, tint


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


def box(parent: QWidget, vertical: bool = False, gap: int = 0):
    layout = (QVBoxLayout if vertical else QHBoxLayout)(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    return layout


class GlassStrip(QFrame):
    """Translucent dock with a reflected rim over the cached canvas."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        style = self.window().appearance
        depth = style.frost / 100
        with QPainter(self) as painter:
            surface = QLinearGradient(0, 0, 0, self.height())
            surface.setColorAt(0, tint("#FFFFFF", .018 + .063 * depth))
            surface.setColorAt(1, tint("#000000", .065 + .12 * depth))
            painter.fillRect(self.rect(), surface)
            bevel(painter, QRectF(self.rect()), style.colors.pools[0][0], depth * .70)


def frame(name: str) -> QFrame:
    item = GlassStrip() if name in ("header", "options", "settingsHeader", "footer") else QFrame()
    item.setObjectName(name)
    return item


def button(text: str, name: str = "", symbol: str = "", color: str = SECONDARY) -> QPushButton:
    item = QPushButton(text)
    item.setObjectName(name)
    item.setCursor(Qt.CursorShape.PointingHandCursor)
    if symbol:
        item.setIcon(icon(symbol, color))
    return item


def choices(name: str, options: dict) -> Choice:
    field = Choice()
    field.setAccessibleName(name)
    field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    field.setMaxVisibleItems(12)
    field.setCursor(Qt.CursorShape.PointingHandCursor)
    field.currentTextChanged.connect(lambda text: field.setToolTip("<qt>" + escape(text) + "</qt>"))
    for key, title in options.items():
        field.addItem(title, key)
    return field


def select(field: Choice, value) -> None:
    field.setCurrentIndex(max(0, field.findData(value)))


def navigation_icon(symbol: str, active: bool) -> QIcon:
    color = TEXT if active else SECONDARY
    if symbol == "download":
        return icon(symbol, color)
    gear = QPixmap(96, 96)
    gear.fill(Qt.GlobalColor.transparent)
    with QPainter(gear) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setWindow(-12, -12, 24, 24)
        painter.setPen(QPen(QColor(color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        painter.drawEllipse(QRectF(-3, -3, 6, 6))
        tooth = QPainterPath()
        tooth.moveTo(-3, -7.24)
        tooth.lineTo(-2.2, -7.8)
        tooth.lineTo(-1.7, -10)
        tooth.lineTo(1.7, -10)
        tooth.lineTo(2.2, -7.8)
        tooth.lineTo(3, -7.24)
        for _ in range(8):
            painter.drawPath(tooth)
            painter.rotate(45)
    return QIcon(gear)


class Segments(QFrame):
    changed = Signal(str)

    def __init__(self, name: str, options: dict[str, str]):
        super().__init__()
        self.setAccessibleName(name)
        self.setObjectName("segments")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.group = QButtonGroup(self)
        self.items = {}
        layout = box(self, gap=2)
        layout.setContentsMargins(2, 2, 2, 2)
        for value, title in options.items():
            item = button(title, "segment")
            item.setCheckable(True)
            item.setAccessibleName(title)
            item.clicked.connect(lambda checked, key=value: self._clicked(key))
            self.items[value] = item
            self.group.addButton(item)
            layout.addWidget(item)
        self.choose(next(iter(options)))

    def choose(self, value: str) -> None:
        self._current = value
        if value not in self.items:
            self.group.setExclusive(False)
        for key, item in self.items.items():
            item.setChecked(value == key)
        self.group.setExclusive(True)

    def _clicked(self, key: str) -> None:
        if key != self._current:
            self._current = key
            self.changed.emit(key)


class FrostSlider(QSlider):
    """A native keyboard-accessible slider with a fixed-width percentage readout."""

    def __init__(self):
        super().__init__(Qt.Orientation.Horizontal)
        self.setAccessibleName("Frost")
        self.setToolTip("Frost intensity · 0% to 100%")
        self.setRange(0, 100)
        self.setPageStep(10)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.sync(Appearance())

    def sync(self, style: Appearance) -> None:
        self.zoom = style.zoom
        self.accent = style.colors.button
        self.face = font(style.px(12), MONO, 500)
        self.setFixedHeight(style.px(34))
        self.setMinimumWidth(style.px(175))
        with QSignalBlocker(self):
            self.setValue(style.frost)
        self.update()

    def _track(self) -> tuple[int, int]:
        pad = round(10 * self.zoom)
        return pad, max(1, self.width() - 2 * pad - round(43 * self.zoom))

    def _drag(self, event) -> None:
        left, span = self._track()
        self.setSliderPosition(QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), round(event.position().x()) - left, span,
        ))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self._drag(event)
        else:
            event.ignore()

    def mouseMoveEvent(self, event) -> None:
        if self.isSliderDown():
            self._drag(event)

    def mouseReleaseEvent(self, event) -> None:
        if self.isSliderDown() and event.button() == Qt.MouseButton.LeftButton:
            self._drag(event)
            self.setSliderDown(False)

    def wheelEvent(self, event) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()

    def paintEvent(self, event) -> None:
        left, span = self._track()
        z = self.zoom
        x, y = left + span * self.value() / 100, self.height() / 2
        center = QPointF(x, y)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(tint("#000000", .65), 6 * z, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(left, y), QPointF(left + span, y))
            for end, color in ((left + span, "#515059"), (x, self.accent)):
                p.setPen(QPen(QColor(color), 4 * z, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(left, y), QPointF(end, y))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tint(self.accent, .30 if self.underMouse() or self.hasFocus() else .12))
            p.drawEllipse(center, 9 * z, 9 * z)
            if self.hasFocus():
                p.setPen(QPen(QColor(self.accent), z))
                p.drawEllipse(center, 9 * z, 9 * z)
            p.setPen(QPen(QColor("#19191D"), z))
            p.setBrush(QColor(self.accent))
            p.drawEllipse(center, 6.5 * z, 6.5 * z)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFFDF9"))
            p.drawEllipse(center, 3.5 * z, 3.5 * z)
            p.setFont(self.face)
            p.setPen(QColor(TEXT))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       f"{self.value()}%")


class Light(QWidget):
    def __init__(self):
        super().__init__()
        self.color = "#71717A"

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            center = QRectF(self.rect()).center()
            radius = self.height() / 2
            halo = QRadialGradient(center, radius)
            halo.setColorAt(0, tint(self.color, .52))
            halo.setColorAt(1, tint(self.color, 0))
            painter.setBrush(halo)
            painter.drawEllipse(center, radius, radius)
            painter.setBrush(QColor(self.color))
            painter.drawEllipse(center, radius * .38, radius * .38)


class Rail:
    def __init__(self, host: QWidget):
        self.host = host
        self.layout = box(host, True)
        self.brand = frame("brand")
        self.brand_row = box(self.brand)
        self.name = label("DOWNLOW", "wordmark")
        self.tag = label("FROST", "frost")
        self.mark = label("", "mark")
        self.brand_row.addWidget(self.name)
        self.brand_row.addStretch()
        self.brand_row.addWidget(self.tag, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.brand_row.addWidget(self.mark)
        self.layout.addWidget(self.brand)
        self.layout.addSpacing(6)
        self.downloads = button("Downloads", "nav")
        self.settings = button("Settings", "nav")
        for item, symbol in ((self.downloads, "download"), (self.settings, "settings")):
            item.setAccessibleName(item.text())
            item.setToolTip(item.text())
            item.setCheckable(True)
            item.setAutoExclusive(True)
            item.setIcon(navigation_icon(symbol, False))
            item.toggled.connect(lambda on, btn=item, name=symbol: btn.setIcon(navigation_icon(name, on)))
            self.layout.addWidget(item)
        self.downloads.setChecked(True)
        self.layout.addStretch(1)
        self.tools = frame("tools")
        self.info = box(self.tools, True)
        self.indicators = {}
        for attr, name in (("yt_dlp", "yt-dlp"), ("ffmpeg", "FFmpeg"), ("ffprobe", "ffprobe"), ("deno", "Deno")):
            row = QWidget()
            line = box(row, gap=5)
            light, title, status = Light(), label(name, "tool"), label("…", "toolState")
            line.addWidget(light)
            line.addWidget(title)
            line.addStretch()
            line.addWidget(status)
            self.indicators[attr] = (row, light, title, status)
            self.info.addWidget(row)
        self.layout.addWidget(self.tools)

    def fit(self, style: Appearance, compact: bool) -> None:
        p = style.px
        self.host.setFixedWidth(p(60 if compact else 208))
        self.name.setVisible(not compact)
        self.tag.setVisible(not compact)
        self.mark.setVisible(compact)
        self.mark.setPixmap(icon("download", style.colors.accent).pixmap(QSize(p(22), p(22))))
        side = p(18 if compact else 20)
        self.brand_row.setContentsMargins(side, 0, side, 0)
        self.brand.setFixedHeight(p(55))
        for btn in (self.downloads, self.settings):
            btn.setIconSize(QSize(p(16), p(16)))
            btn.setText("" if compact else "  " + btn.accessibleName())
            btn.setProperty("collapsed", compact)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.info.setSpacing(p(8))
        self.info.setContentsMargins(p(22 if compact else 16), p(16), p(20), p(16))
        for _, light, title, status in self.indicators.values():
            light.setFixedSize(p(16), p(16))
            title.setVisible(not compact)
            status.setVisible(not compact)

    def update_tools(self, tools, appearance: Appearance) -> None:
        for key, (row, light, title, status) in self.indicators.items():
            path = getattr(tools, key) if tools else None
            status.setText("OK" if path else "MISSING" if tools else "…")
            light.color = appearance.colors.dot if path else "#F87171" if tools else "#71717A"
            row.setToolTip(f"{title.text()} — {path or status.text()}")
            row.setAccessibleName(f"{title.text()} {status.text()}")
            light.update()


class Toast(QFrame):
    """A dismissible notice clipped to the content pane, above the footer."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("toast")
        self.message = label("", "notice")
        self.message.setWordWrap(True)
        self.dismiss = button("×", "quiet")
        self.dismiss.setAccessibleName("Dismiss notification")
        self.dismiss.clicked.connect(self.hide)
        self.line = box(self)
        self.line.addWidget(self.message, 1)
        self.line.addWidget(self.dismiss)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.hide)
        parent.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Resize and self.isVisible():
            self.reposition()
        return False

    def announce(self, message: str) -> None:
        if not message:
            self.hide()
            return
        text = " ".join(message.splitlines())
        self.message.setText(text if len(text) <= 180 else text[:179] + "…")
        self.ensurePolished()
        self.reposition()
        self.show()
        self.raise_()
        self.timeout.start(3100)

    def reposition(self) -> None:
        parent = self.parentWidget()
        p = self.window().appearance.px
        self.line.setContentsMargins(p(13), p(6), p(6), p(6))
        self.line.setSpacing(p(8))
        self.dismiss.setFixedSize(p(26), p(26))
        gap = p(14)
        width = self.message.fontMetrics().horizontalAdvance(self.message.text()) + p(60)
        width = max(1, min(width, p(540), parent.width() - 2 * gap))
        height = max(p(40), self.line.totalHeightForWidth(width))
        self.setGeometry(parent.width() - width - gap, max(gap, parent.height() - height - p(52)), width, height)
