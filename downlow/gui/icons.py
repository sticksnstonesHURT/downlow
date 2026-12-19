"""Built-in vector artwork. No theme, image format plugin or symbol font required."""
from functools import lru_cache

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit

MUTED = "#9DA7B3"

_PATHS = {
    "download": "M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
    "folder": "M2 19V5a1 1 0 0 1 1-1h6l2 3h10a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1ZM2 10h20",
    "link": "M10 14l4-4M8 11l-3 3a4 4 0 0 0 5.7 5.7l3-3M16 13l3-3a4 4 0 0 0-5.7-5.7l-3 3",
    "paste": "M9 5H6a2 2 0 0 0-2 2v13a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1V7a2 2 0 0 0-2-2h-3M9 3h6v4H9zM9 12h6m-6 4h4",
    "fetch": "M17 10a7 7 0 1 0-14 0 7 7 0 1 0 14 0ZM15 15l6 6",
    "plus": "M12 5v14M5 12h14",
    "check": "M5 12l4 4L19 6",
    "missing": "M12 3 2 21h20ZM12 9v5m0 3v.1",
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
    "chevron": "M5 9l7 7 7-7",
    "cancel": "M6 6l12 12M6 18 18 6",
    "details": "M4 3h16v18H4zM8 8h8M8 12h8M8 16h5",
    "copy": "M8 8h13v13H8zM16 5V3H3v13h2",
}


@lru_cache(maxsize=64)
def icon(name: str, color: str = MUTED) -> QIcon:
    """Render locally with QtSvg, then let QIcon select the physical pixel size."""
    background = ""
    if name == "logo":
        background = '<rect width="24" height="24" rx="5" fill="#238636"/>'
        path, color = _PATHS["download"], "#FFFFFF"
    else:
        path = _PATHS[name]
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">
    {background}<path d="{path}" fill="none" stroke="{color}" stroke-width="2"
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


def glyph(name: str, color: str, size: int, role: str, *, box: int = 0) -> QLabel:
    label = QLabel()
    label.setObjectName(role)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    if box:
        label.setFixedSize(icon_size(box))
    label.setPixmap(icon(name, color).pixmap(icon_size(size), label.devicePixelRatioF()))
    return label


def add_clear_action(field: QLineEdit) -> None:
    action = field.addAction(icon("cancel"), QLineEdit.ActionPosition.TrailingPosition)
    action.setText("Clear")
    action.triggered.connect(field.clear)
    action.setVisible(bool(field.text()))
    field.textChanged.connect(lambda text: action.setVisible(bool(text)))
