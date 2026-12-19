"""Short-lived prompts and reports for the Downloads page."""
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThreadPool, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QLabel, QLineEdit,
    QPlainTextEdit, QVBoxLayout, QWidget,
)

from downlow import DownloadError, ErrorCode
from downlow.config import VALID_BROWSERS

from .controller import Job
from .icons import icon, icon_size
from .style import CheckBox, ComboBox
from .worker import redact_diagnostics


def _starting_directory(initial: str) -> Path:
    """Find a usable ancestor without falling back to the filesystem root."""
    initial = initial.strip()
    if not initial:
        return Path.home()
    try:
        path = Path(initial).expanduser().absolute()
    except (OSError, RuntimeError, ValueError):
        return Path.home()
    while path != path.parent:
        try:
            if path.is_dir():
                return path
        except (OSError, ValueError):
            pass
        path = path.parent
    return Path.home()


def choose_path(
    field: QLineEdit, title: str, selected: Callable[[str], None], *, scale: float, file: bool = False,
) -> None:
    if field.property("locatingDirectory"):
        return
    field.setProperty("locatingDirectory", True)
    initial = field.text()

    def show(directory: Path) -> None:
        field.setProperty("locatingDirectory", False)
        if not field.isVisible() or not field.isEnabled() or field.text() != initial:
            return
        dialog = QFileDialog(field.window(), title, str(directory))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        minimum = QSize(680, 440) * scale
        if screen := field.screen():
            minimum = minimum.boundedTo(screen.availableGeometry().size() * 0.9)
        dialog.setMinimumSize(minimum)
        if file:
            dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
            dialog.setNameFilter("Text files (*.txt);;All files (*)")
        else:
            dialog.setFileMode(QFileDialog.FileMode.Directory)
            dialog.setOption(QFileDialog.Option.ShowDirsOnly)
        dialog.fileSelected.connect(selected)
        dialog.open()

    def locate() -> None:
        # Mounted drives can be slow. Only construct widgets back on the GUI thread.
        directory = _starting_directory(initial)
        try:
            QTimer.singleShot(0, field, lambda: show(directory))
        except RuntimeError:
            # The owning window can be destroyed while a drive is responding.
            return

    QThreadPool.globalInstance().start(locate)


class DetailsDialog(QDialog):
    def __init__(self, job: Job, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Download details")
        self.resize(600, 350)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        message = job.error.message if job.error else job.state.value
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setPlainText(f"{redact_diagnostics(message)[:2048]}\n\n{job.diagnostics}".strip())
        layout.addWidget(self.report)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        copy = buttons.addButton("Copy", QDialogButtonBox.ButtonRole.ActionRole)
        for button, symbol in ((copy, "copy"), (buttons.button(QDialogButtonBox.StandardButton.Close), "cancel")):
            button.setIcon(icon(symbol))
            button.setIconSize(icon_size(16))
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.report.toPlainText()))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class CookieDialog(QDialog):
    def __init__(self, error: DownloadError, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Retry with browser cookies")
        self.setMinimumWidth(390)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)
        reason = "Rate limit reached" if error.code is ErrorCode.RATE_LIMITED else "Sign-in required"
        title = QLabel(reason)
        title.setObjectName("heading")
        layout.addWidget(title)
        note = QLabel("Allow yt-dlp to use cookies from a browser where you’re signed in to YouTube?")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.browser = ComboBox()
        self.browser.setAccessibleName("Browser")
        self.browser.addItems(VALID_BROWSERS)
        layout.addWidget(self.browser)
        if sys.platform == "win32":
            hint = QLabel("Close Chromium-based browsers before retrying to unlock their cookies.")
            hint.setObjectName("hint")
            hint.setWordWrap(True)
            layout.addWidget(hint)
        self.remember = CheckBox("Remember this browser after success")
        layout.addWidget(self.remember)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Retry)
        retry = buttons.button(QDialogButtonBox.StandardButton.Retry)
        retry.setObjectName("primary")
        retry.setIcon(icon("retry", "#FFFFFF"))
        retry.setIconSize(icon_size(16))
        cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel.setIcon(icon("cancel"))
        cancel.setIconSize(icon_size(16))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
