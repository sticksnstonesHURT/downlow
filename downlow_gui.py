#!/usr/bin/env python3
"""Launch the optional Downlow desktop client."""
import sys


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

    from downlow.gui.main_window import MainWindow

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("Downlow")
    app.setStyle("Fusion")
    window = MainWindow()
    app.aboutToQuit.connect(window.controller.shutdown)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
