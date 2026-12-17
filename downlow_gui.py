#!/usr/bin/env python3
"""Launch the optional Downlow desktop client."""
import os
import sys

from downlow import load_settings


def _apply_ui_scale() -> None:
    """Qt reads its scale factor during application construction."""
    if "QT_SCALE_FACTOR" in os.environ:
        return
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

    _apply_ui_scale()
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    from downlow.gui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("Downlow")
    app.setStyle("Fusion")
    window = MainWindow()
    app.aboutToQuit.connect(window.controller.shutdown)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
