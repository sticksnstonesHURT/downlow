#!/usr/bin/env python3
"""Launch the optional Downlow desktop client."""
import os
import sys

from downlow import load_settings


def _apply_ui_scale(scale: str | None = None) -> None:
    """Set the native Qt scale before application construction on supported desktops."""
    if "QT_SCALE_FACTOR" in os.environ:
        return
    if scale is None:
        scale = load_settings().ui_scale
    if scale != "auto":
        os.environ["QT_SCALE_FACTOR"] = str(int(scale) / 100)


def main() -> int:
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtWidgets import QApplication
    except ModuleNotFoundError as exc:
        if exc.name != "PySide6":
            raise
        print("Install the GUI with python -m pip install -r requirements-gui.txt", file=sys.stderr)
        return 1

    from downlow.gui.controller import QueueController, read_profile
    from downlow.gui.main_window import MainWindow

    profile = read_profile()
    # Wayland/WSLg needs native popup coordinates. Leave scaling to apply_theme there.
    wayland = "WAYLAND_DISPLAY" in os.environ or "WSL_DISTRO_NAME" in os.environ or os.path.exists("/mnt/wslg")
    if not wayland:
        _apply_ui_scale(profile[0].ui_scale)
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("Downlow")
    app.setStyle("Fusion")
    window = MainWindow(QueueController(profile=profile))
    window.show()
    try:
        return app.exec()
    finally:
        # The normal close path is asynchronous. Join only after the UI loop exits.
        window.controller.shutdown()


if __name__ == "__main__":
    sys.exit(main())
