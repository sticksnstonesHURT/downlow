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
    from downlow.gui.icons import icon
    from downlow.gui.main_window import MainWindow

    profile = read_profile()
    # Keep native coordinates on Wayland and native per-monitor DPI on Windows.
    # apply_theme can account for the OS scale once a screen is available.
    if sys.platform != "win32" and not (
        "WAYLAND_DISPLAY" in os.environ or "WSL_DISTRO_NAME" in os.environ
        or os.environ.get("XDG_SESSION_TYPE") == "wayland"
        or os.environ.get("QT_QPA_PLATFORM", "").startswith("wayland")
        or os.path.exists("/mnt/wslg")
    ):
        _apply_ui_scale(profile[0].ui_scale)
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("Downlow")
    app.setWindowIcon(icon("logo"))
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
