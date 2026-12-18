"""Short-lived prompts and reports for the Downloads page."""
import sys
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QLabel, QListWidget, QListWidgetItem,
    QPlainTextEdit, QVBoxLayout, QWidget,
)

from downlow import DownloadError, ErrorCode, SubtitleTrack
from downlow.commands import ENGLISH_SUBTITLES
from downlow.config import VALID_BROWSERS

from .controller import Job
from .style import ComboBox


def choose_path(parent: QWidget, title: str, selected: Callable[[str], None], *, file: bool = False) -> None:
    """Open the native picker without resolving the current path on the UI thread."""
    dialog = QFileDialog(parent, title)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    if file:
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setNameFilter("Text files (*.txt);;All files (*)")
    else:
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setOption(QFileDialog.Option.ShowDirsOnly)
    dialog.fileSelected.connect(selected)
    dialog.open()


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
        self.report.setPlainText(f"{message}\n\n{job.diagnostics}".strip())
        layout.addWidget(self.report)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        copy = buttons.addButton("Copy", QDialogButtonBox.ButtonRole.ActionRole)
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
        self.remember = QCheckBox("Remember this browser after success")
        layout.addWidget(self.remember)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Retry)
        buttons.button(QDialogButtonBox.StandardButton.Retry).setObjectName("primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class SubtitleDialog(QDialog):
    def __init__(
        self, tracks: tuple[SubtitleTrack, ...] | None, selected: tuple[SubtitleTrack, ...],
        parent: QWidget,
    ):
        super().__init__(parent)
        self.setWindowTitle("Choose subtitles")
        self.resize(410, 310)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        self.options = QListWidget()
        self.options.setAccessibleName("Subtitle tracks")
        if tracks is None:
            self._option("English, including automatic captions", ENGLISH_SUBTITLES, bool(selected))
        for track in tracks or ():
            kind = "Automatic" if track.is_auto else "Uploaded"
            self._option(f"{track.name} ({track.code})  ·  {kind}", (track,), track in selected)
        layout.addWidget(QLabel("Select tracks to embed, or leave all unchecked to skip."))
        layout.addWidget(self.options)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _option(self, label: str, tracks: tuple[SubtitleTrack, ...], checked: bool) -> None:
        item = QListWidgetItem(label, self.options)
        item.setData(Qt.ItemDataRole.UserRole, tracks)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def selection(self) -> tuple[SubtitleTrack, ...]:
        tracks = []
        for index in range(self.options.count()):
            item = self.options.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                tracks.extend(item.data(Qt.ItemDataRole.UserRole))
        return tuple(tracks)
