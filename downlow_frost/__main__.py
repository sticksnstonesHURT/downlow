"""Start with python -m downlow_frost or python downlow_frost/__main__.py."""
import argparse
import json
import os
import sys
from pathlib import Path

if not __package__ and not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _report(data: dict, output: Path | None) -> int:
    message = json.dumps(data, sort_keys=True)
    if sys.stdout is not None:
        print(message)
    if output is not None:
        try:
            output.write_text(message + "\n", encoding="utf-8")
        except OSError as exc:
            if sys.stderr is not None:
                print(exc, file=sys.stderr)
            return 1
    return 0 if data["ok"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Downlow Frost")
    parser.add_argument("--check-desktop", action="store_true", help="run an isolated startup check and exit")
    parser.add_argument("--check-output", type=Path, help="save the desktop check as JSON")
    args, qt_args = parser.parse_known_args()
    if args.check_output and not args.check_desktop:
        parser.error("--check-output requires --check-desktop")
    # WSLg may export DISPLAY alongside Wayland without installing XCB.
    if sys.platform == "linux" and os.environ.get("WAYLAND_DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "wayland")
    try:
        from PySide6.QtCore import Qt, QTemporaryDir, QThreadPool, QTimer
        from PySide6.QtGui import QFontDatabase, QGuiApplication
        from PySide6.QtWidgets import QApplication
    except ModuleNotFoundError as exc:
        if exc.name != "PySide6":
            raise
        return _report({"ok": False, "error": "Install requirements-gui.txt to run the desktop app."},
                       args.check_output)

    from downlow.gui.controller import QueueController, read_profile
    from downlow_frost.native import configure_downloads, has_windows_console, sweep_staging
    from downlow_frost.theme import prepare_application
    from downlow_frost.window import FrostWindow

    # Keep Qt's native logical coordinates on both Windows and Wayland.
    configure_downloads()
    check = args.check_desktop
    scratch = QTemporaryDir() if check else None
    if scratch is not None and not scratch.isValid():
        return _report({"ok": False, "error": "Could not isolate the check profile."}, args.check_output)
    config = Path(scratch.path()) / "config.json" if scratch is not None else None
    profile = read_profile(config)
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication([sys.argv[0], *qt_args])
    prepare_application(app)
    if not check:
        QThreadPool.globalInstance().start(sweep_staging)
    controller = QueueController(config_file=config, profile=profile)
    window = FrostWindow(controller)
    if check:
        # Exercise the actual frozen entry point with an isolated profile.
        # No network request or download is made by this diagnostic.
        def verify() -> None:
            tools = controller.tools
            ready = all((tools.yt_dlp, tools.ffmpeg, tools.ffprobe, tools.deno))
            fonts = {"Roboto", "Oswald", "JetBrains Mono"} <= set(QFontDatabase.families())
            window.rail.settings.click()
            slider = window.settings.frost
            initial = slider.value()
            slider.setValue(0)
            matte = window.canvas.grab(window.canvas.shell.geometry()).toImage()
            slider.setValue(100)
            glass = window.canvas.grab(window.canvas.shell.geometry()).toImage()
            rendered = not matte.isNull() and not glass.isNull()
            frost = window.appearance.frost == 100 and matte != glass
            slider.setValue(initial)
            console = has_windows_console()
            app.exit(_report({
                "ok": ready and fonts and rendered and frost and not (getattr(sys, "frozen", False) and console),
                "platform": app.platformName(), "windows_console": console,
                "fonts": fonts, "tools": ready, "window": rendered, "frost": frost,
                "native_backdrop": window.native_backdrop,
            }, args.check_output))

        controller.tools_ready.connect(lambda: QTimer.singleShot(150, verify))
        QTimer.singleShot(15000, lambda: app.exit(_report(
            {"ok": False, "error": "Desktop check timed out."}, args.check_output,
        )))
    window.show()
    try:
        return app.exec()
    finally:
        controller.shutdown()


if __name__ == "__main__":
    sys.exit(main())
