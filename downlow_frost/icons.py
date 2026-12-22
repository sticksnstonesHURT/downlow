"""Built-in vector artwork. No theme, image format plugin or symbol font required."""
from functools import lru_cache

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

MUTED = "#9DA7B3"

_PATHS = {
    "download": "M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
    "folder": "M2 19V5a1 1 0 0 1 1-1h6l2 3h10a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1ZM2 10h20",
    "fetch": "M17 10a7 7 0 1 0-14 0 7 7 0 1 0 14 0ZM15 15l6 6",
    "check": "M5 12l4 4L19 6",
    "retry": "M3 11a9 9 0 1 1 2 7M3 4v7h7",
    "clear": "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
    "stop": "M5 5h14v14H5z",
    "chevron": "M5 9l7 7 7-7",
    "cancel": "M6 6l12 12M6 18 18 6",
    "copy": "M8 8h13v13H8zM16 5V3H3v13h2",
}


@lru_cache(maxsize=64)
def icon(name: str, color: str = MUTED) -> QIcon:
    """Render locally with QtSvg, then let QIcon select the physical pixel size."""
    path = _PATHS[name]
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">
    <path d="{path}" fill="none" stroke="{color}" stroke-width="2"
        stroke-linecap="round" stroke-linejoin="round"/></svg>"""
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    if not renderer.isValid():
        raise ValueError(f"Invalid built-in icon {name!r}")
    result = QIcon()
    for pixels in (16, 20, 24, 32, 48, 64, 96):
        image = QPixmap(pixels, pixels)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            renderer.render(painter)
        result.addPixmap(image)
    return result


def icon_size(extent: int) -> QSize:
    """Follow the app's logical font scale. Qt accounts for native display DPI."""
    pixels = QApplication.font().pixelSize()
    return QSize(extent, extent) * (pixels / 15 if pixels > 0 else 1)
