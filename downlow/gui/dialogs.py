"""User choices that require a little more space than the main toolbar."""
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from downlow import CookieSettings, DownloadError, ErrorCode, Settings, SponsorBlock, SubtitleTrack
from downlow.commands import ENGLISH_SUBTITLES
from downlow.config import VALID_BROWSERS, valid_rate_limit

from .activity import MODES
from .controller import Job, QueueController
from .style import ComboBox

QUALITIES = (2160, 1440, 1080, 720, 480)
SPONSORS = {
    SponsorBlock.NONE: "Off", SponsorBlock.MARK: "Mark sponsors",
    SponsorBlock.SKIP: "Skip sponsors", SponsorBlock.DEEP: "Deep clean",
}


class SettingsDialog(QDialog):
    def __init__(self, controller: QueueController, parent: QWidget):
        super().__init__(parent)
        self.controller = controller
        settings = controller.preferences()
        self.ui_scale = settings.ui_scale
        self.setWindowTitle("Settings")
        self.setMinimumWidth(640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 16, 22, 16)
        layout.setSpacing(10)
        fields = QGridLayout()
        fields.setHorizontalSpacing(14)
        fields.setVerticalSpacing(7)
        fields.setColumnStretch(1, 1)
        fields.setColumnStretch(3, 1)
        layout.addLayout(fields)

        def heading(row: int, text: str) -> None:
            label = QLabel(text)
            label.setObjectName("heading")
            fields.addWidget(label, row, 0, 1, 4)

        def path_field(row: int, label: str, value: str, *, file: bool = False) -> QLineEdit:
            edit = QLineEdit(value)
            edit.setAccessibleName(label)
            button = QPushButton("Browse…")
            button.setAccessibleName(f"Browse for {label.lower()}")
            button.clicked.connect(lambda: self._browse(edit, label, file))
            line = QHBoxLayout()
            line.setSpacing(8)
            line.addWidget(edit, 1)
            line.addWidget(button)
            fields.addWidget(QLabel(label), row, 0)
            fields.addLayout(line, row, 1, 1, 3)
            return edit

        def choice(row: int, column: int, label: str, options: dict, value) -> ComboBox:
            box = ComboBox()
            box.setAccessibleName(label)
            for key, text in options.items():
                box.addItem(text, key)
            box.setCurrentIndex(max(0, box.findData(value)))
            fields.addWidget(QLabel(label), row, column)
            fields.addWidget(box, row, column + 1)
            return box

        heading(0, "Download folders")
        self.video_dir = path_field(1, "Video folder", str(settings.video_dir))
        self.music_dir = path_field(2, "Music folder", str(settings.music_dir))

        heading(3, "Download defaults")
        speeds = {value: value for value in ("250K", "500K", "1M", "2M", "5M")}
        self.rate_limit = choice(4, 0, "Speed limit", {"": "Unlimited", **speeds}, settings.rate_limit)
        self.rate_limit.setEditable(True)
        self.rate_limit.setInsertPolicy(ComboBox.InsertPolicy.NoInsert)
        self.rate_limit.setToolTip("Choose a preset or type a custom byte rate such as 1.5M.")
        self.rate_limit.setEditText(settings.rate_limit or "Unlimited")
        self.container = choice(4, 2, "Container", {"mkv": "MKV (recommended)", "mp4": "MP4"}, settings.container)
        self.mode = choice(5, 0, "Mode", {m.value: name for m, name in MODES.items()}, settings.default_mode)
        heights = {None: "Best", **{n: f"{n}p" for n in QUALITIES}}
        if settings.default_quality:
            heights.setdefault(settings.default_quality, f"{settings.default_quality}p")
        self.quality = choice(5, 2, "Max quality", heights, settings.default_quality)
        self.subtitles = choice(6, 0, "Subtitles", {"off": "Off", "en": "English"}, settings.default_subtitles)
        self.sponsor = choice(6, 2, "SponsorBlock", {p.value: name for p, name in SPONSORS.items()},
                              settings.default_sponsorblock)

        heading(7, "Cookies")
        browsers = {"": "None", **{name: name for name in VALID_BROWSERS}}
        if settings.cookies.browser:
            browsers.setdefault(settings.cookies.browser, settings.cookies.browser)
        self.browser = choice(8, 0, "Browser", browsers, settings.cookies.browser)
        hint = QLabel("A cookie file takes priority over the browser.")
        hint.setObjectName("hint")
        fields.addWidget(hint, 8, 2, 1, 2)
        self.cookies_file = path_field(9, "Cookie file", settings.cookies.file, file=True)
        self.cookies_file.setPlaceholderText("Optional cookies.txt")
        self.cookies_file.setClearButtonEnabled(True)

        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setObjectName("error")
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse(self, field: QLineEdit, label: str, file: bool) -> None:
        if file:
            path, _ = QFileDialog.getOpenFileName(self, label, field.text(), "Text files (*.txt);;All files (*)")
        else:
            path = QFileDialog.getExistingDirectory(self, label, field.text())
        if path:
            field.setText(path)

    def accept(self) -> None:
        limit = self.rate_limit.currentText().strip()
        if limit.lower() == "unlimited":
            limit = ""
        video, music = self.video_dir.text().strip(), self.music_dir.text().strip()
        try:
            if not video or not music:
                raise ValueError("Choose both a video and a music folder.")
            if not valid_rate_limit(limit):
                self.rate_limit.setFocus()
                raise ValueError("Enter a positive speed such as 500K or 1.5M, or choose Unlimited.")
            self.controller.save_preferences(Settings(
                video_dir=Path(video).expanduser(), music_dir=Path(music).expanduser(),
                cookies=CookieSettings(self.browser.currentData(), self.cookies_file.text().strip()),
                rate_limit=limit, container=self.container.currentData(),
                default_mode=self.mode.currentData(), default_quality=self.quality.currentData(),
                default_subtitles=self.subtitles.currentData(), default_sponsorblock=self.sponsor.currentData(),
                ui_scale=self.ui_scale,
            ))
        except (ValueError, RuntimeError, OSError) as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        super().accept()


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
