"""Smoked Quartz Glass layers, drawn in Qt logical pixels."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from random import Random
from typing import ClassVar

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QIcon, QImage, QLinearGradient, QPainter, QPainterPath,
    QPalette, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QWidget

from downlow.gui.icons import icon

TEXT = "#F4F4F5"
SECONDARY = "#C0C1CA"
DIM = "#A6A7B2"
MONO = "JetBrains Mono"
SCALES = (100, 125, 150, 175, 200)
LEGACY_GLASS = {"subtle": 25, "balanced": 65, "deep": 100}


@dataclass(frozen=True)
class Palette:
    label: str
    base: str
    window: str
    rail: str
    opacity: float
    rail_opacity: float
    accent: str
    button: str
    hover: str
    dot: str
    pools: tuple[tuple[str, float], ...]


QUARTZ = Palette(
    "Smoked Quartz Glass", "#060709", "#0D1118", "#090E15", .65, .47,
    "#F59E0B", "#F4F4F5", "#E4E4E7", "#F59E0B",
    (("#A7CBF2", .64), ("#6E95B8", .58), ("#FFAC33", .20)),
)


@dataclass(frozen=True)
class Appearance:
    identity: ClassVar[str] = "quartz-glass"
    colors: ClassVar[Palette] = QUARTZ
    frost: int = 65
    scale: int = 100

    @property
    def zoom(self) -> float:
        return self.scale / 100

    def px(self, value: float) -> int:
        return round(self.zoom * value)

    @classmethod
    def read(cls, prefs: QSettings) -> "Appearance":
        if prefs.contains("identity") and prefs.value("identity") != cls.identity:
            prefs.setValue("identity", cls.identity)
        if not prefs.contains("frost") and prefs.contains("glass"):
            legacy = str(prefs.value("glass"))
            if legacy in LEGACY_GLASS:
                prefs.setValue("frost", LEGACY_GLASS[legacy])
                prefs.remove("glass")
        try:
            frost = min(100, max(0, int(str(prefs.value("frost", cls.frost)))))
        except ValueError:
            frost = cls.frost
        scale = str(prefs.value("scale"))
        return cls(frost=frost, scale=int(scale) if scale in map(str, SCALES) else cls.scale)

    def store(self, prefs: QSettings) -> None:
        for key in ("identity", "frost", "scale"):
            prefs.setValue(key, getattr(self, key))


def tint(color: str, alpha: float) -> QColor:
    result = QColor(color)
    result.setAlphaF(min(1., max(0., alpha)))
    return result


def font(size: int, family: str = "Roboto", weight: int = 400) -> QFont:
    face = QFont(family)
    face.setPixelSize(size)
    face.setWeight(QFont.Weight(weight))
    # The Windows host can resample WSLg surfaces after text is rasterized.
    # Grayscale antialiasing avoids colored fringes on the transparent layers.
    face.setStyleStrategy(QFont.StyleStrategy.NoSubpixelAntialias)
    return face


def prepare_application(app: QApplication) -> None:
    app.setApplicationName("Downlow Frost")
    app.setStyle("Fusion")
    for path in Path(__file__).with_name("fonts").glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(path))
    app.setFont(font(13))
    palette = app.palette()
    role = QPalette.ColorRole
    for key, color in {
        role.Window: "#111113", role.WindowText: TEXT, role.Base: "#151517",
        role.AlternateBase: "#1B1B1E", role.Button: "#222224", role.ButtonText: TEXT,
        role.Text: TEXT, role.PlaceholderText: "#868690", role.Highlight: "#7A531B",
        role.HighlightedText: "#FFFFFF", role.ToolTipBase: "#151517", role.ToolTipText: TEXT,
    }.items():
        palette.setColor(key, QColor(color))
    app.setPalette(palette)
    mark = QIcon()
    for size in (16, 32, 48, 64, 128):
        image = QPixmap(size, size)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#F59E0B"))
            p.drawRoundedRect(QRectF(image.rect()), size * .21, size * .21)
            inset = round(size * .12)
            icon("download", "#09090B").paint(p, image.rect().adjusted(inset, inset, -inset, -inset))
        mark.addPixmap(image)
    app.setWindowIcon(mark)


def _pool(p: QPainter, x: float, y: float, rx: float, ry: float, color: str, opacity: float) -> None:
    p.save()
    p.translate(x, y)
    p.scale(rx, ry)
    gradient = QRadialGradient(QPointF(0, 0), 1)
    gradient.setColorAt(0, tint(color, opacity))
    gradient.setColorAt(.56, tint(color, opacity * .42))
    gradient.setColorAt(1, tint(color, 0))
    p.fillRect(QRectF(-1, -1, 2, 2), gradient)
    p.restore()


@lru_cache(maxsize=1)
def grain_tile() -> QPixmap:
    """One deterministic, one-device-pixel grain pattern for all surfaces."""
    side = 128
    noise = Random(443).randbytes(side * side)
    return QPixmap.fromImage(QImage(noise, side, side, side, QImage.Format.Format_Grayscale8))


def bevel(p: QPainter, area: QRectF, color: str, depth: float) -> None:
    """A one-pixel reflection, brightest at the left and fading into the tint."""
    rim = QLinearGradient(area.topLeft(), area.topRight())
    rim.setColorAt(0., tint("#FFFFFF", .10 + .36 * depth))
    rim.setColorAt(.48, tint("#FFFFFF", .055 + .12 * depth))
    rim.setColorAt(1., tint(color, .07 + .25 * depth))
    p.fillRect(QRectF(area.x(), area.y(), area.width(), 1), rim)


class Backdrop(QWidget):
    """Blend two cached surfaces. Dragging never rebuilds geometry, grain or gradients."""

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.appearance = Appearance()
        self.shell = QWidget(self)
        self.rail = QWidget(self.shell)
        self._key = None
        self._matte = self._glass = QPixmap()

    def paintEvent(self, event) -> None:
        dpr = self.devicePixelRatioF()
        key = (self.size(), dpr, self.shell.geometry(), self.rail.width())
        if self._key != key:
            self._key = key
            self._matte = self._surface(dpr, False)
            self._glass = self._surface(dpr, True)
        with QPainter(self) as p:
            depth = self.appearance.frost / 100
            if depth < 1:
                p.drawPixmap(0, 0, self._matte)
            if depth:
                p.setOpacity(depth)
                p.drawPixmap(0, 0, self._glass)

    def _surface(self, dpr: float, glass: bool) -> QPixmap:
        colors = self.appearance.colors
        surface = QPixmap(self.size() * dpr)
        surface.setDevicePixelRatio(dpr)
        surface.fill(QColor(colors.base))
        with QPainter(surface) as p:
            if glass:
                # Soft illumination is independent of desktop blur and wallpaper.
                # Draw broad pools at low resolution, keeping grain and edges sharp.
                w, h = self.width(), self.height()
                lights = QPixmap(max(1, w // 3), max(1, h // 3))
                lights.fill(QColor(colors.base))
                with QPainter(lights) as lp:
                    lp.scale(lights.width(), lights.height())
                    for (x, y, rx, ry), (color, strength) in zip(
                        ((.13, .06, .58, .66), (.90, .93, .48, .66), (.63, .20, .38, .44)),
                        colors.pools,
                    ):
                        _pool(lp, x, y, rx, ry, color, strength)
                    _pool(lp, .02, .80, .31, .40, colors.pools[0][0], .15)
                    _pool(lp, .93, .78, .16, .26, colors.accent, .22)
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawPixmap(self.rect(), lights)
                p.setPen(tint("#FFFFFF", .038))
                for x in range(0, w, 48):
                    p.drawLine(x, 0, x, h)
                for y in range(0, h, 48):
                    p.drawLine(0, y, w, y)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._panel(p, glass)
        return surface

    def _panel(self, p: QPainter, glass: bool) -> None:
        c = self.appearance.colors
        area = QRectF(self.shell.geometry()).adjusted(.5, .5, -.5, -.5)
        shape = QPainterPath()
        shape.addRect(area)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for width, opacity in ((18, .045), (10, .10), (4, .18)):
            p.setPen(QPen(tint("#000000", opacity), width))
            p.drawPath(shape.translated(0, width * .24))
        p.save()
        p.setClipPath(shape)
        p.fillRect(area, tint(c.window, c.opacity if glass else 1.))
        if glass:
            reflection = QLinearGradient(area.topLeft(), area.bottomRight())
            for stop, strength in ((0., .13), (.24, .018), (.36, .056), (.53, 0.), (.83, .018)):
                reflection.setColorAt(stop, tint("#FFFFFF", strength))
            reflection.setColorAt(1., tint(c.pools[1][0], .075))
            p.fillRect(area, reflection)
        rail = QRectF(area.left(), area.top(), self.rail.width(), area.height())
        p.fillRect(rail, tint(c.rail, c.rail_opacity if glass else 1.))
        p.fillRect(QRectF(rail.right() - 1, rail.top(), 1, rail.height()), tint("#FFFFFF", .14))
        p.fillRect(QRectF(rail.right(), rail.top(), 1, rail.height()), tint("#000000", .30))
        if glass:
            p.save()
            dpr = p.device().devicePixelRatioF()
            p.scale(1 / dpr, 1 / dpr)
            p.setOpacity(.057)
            p.drawTiledPixmap(p.device().rect(), grain_tile())
            p.restore()
        bevel(p, area, c.pools[0][0], float(glass))
        p.restore()
        p.setPen(QPen(tint("#FFFFFF", .26 if glass else .12), 1))
        p.drawPath(shape)
