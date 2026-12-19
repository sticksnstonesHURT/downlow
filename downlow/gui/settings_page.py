"""Editable desktop preferences in the main window, independent of running jobs."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Slot
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLineEdit, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from downlow import CookieSettings, DownloadMode, Settings, SponsorBlock
from downlow.config import UI_SCALES, VALID_BROWSERS, valid_rate_limit

from .controller import QueueController
from .dialogs import choose_path
from .style import ACCENT, Button, ComboBox, ElidedLabel, icon, label

QUALITIES = (2160, 1440, 1080, 720, 480)
SUBTITLE_LABELS = {
    "off": "Off",
    "en_auto_fallback": "English (Auto fallback)",
    "en_manual": "English (Manual / SDH only)",
    "en_auto": "English (Auto-generated)",
}
SPONSORS = {
    SponsorBlock.NONE: "Off", SponsorBlock.MARK: "Mark sponsors",
    SponsorBlock.SKIP: "Skip sponsors", SponsorBlock.DEEP: "Deep clean",
}


def _group(title: str, symbol: str, *, span: int = -1) -> tuple[QFrame, QGridLayout]:
    frame = QFrame()
    frame.setObjectName("group")
    grid = QGridLayout(frame)
    grid.setContentsMargins(17, 11, 17, 12)
    grid.setHorizontalSpacing(14)
    grid.setVerticalSpacing(7)
    header = QHBoxLayout()
    header.setSpacing(8)
    glyph = label("", "hint")
    glyph.setPixmap(icon(symbol, ACCENT).pixmap(18, 18))
    header.addWidget(glyph)
    header.addWidget(label(title, "section"))
    header.addStretch()
    grid.addLayout(header, 0, 0, 1, span)
    return frame, grid


def _choice(name: str, options: dict, *, numeric: bool = False) -> ComboBox:
    box = ComboBox()
    box.setAccessibleName(name)
    box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    box.setProperty("numeric", numeric)
    for key, text in options.items():
        box.addItem(text, key)
    return box


def mode_choices(format_label: str) -> tuple[ComboBox, ComboBox]:
    mode = _choice("Mode", {"video": "Video", "audio": "Audio"})
    audio_format = _choice(format_label, {"audio_mp3": "MP3", "audio_original": "Opus (Original)"})
    audio_format.setToolTip("Original keeps the source audio. Its codec may vary.")
    return mode, audio_format


def restore_mode(mode: ComboBox, audio_format: ComboBox, default: str) -> None:
    # Legacy audio_both opens as Audio with MP3 selected.
    audio = "audio_original" if default == "audio_original" else "audio_mp3"
    audio_format.setCurrentIndex(audio_format.findData(audio))
    mode.setCurrentIndex(mode.findData("video" if default == "video" else "audio"))


def selected_mode(mode: ComboBox, audio_format: ComboBox) -> DownloadMode:
    return DownloadMode.VIDEO if mode.currentData() == "video" else DownloadMode(audio_format.currentData())


class SettingsPage(QWidget):
    def __init__(self, controller: QueueController, scale: float = 1.0):
        super().__init__()
        self._scale = scale
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        header = QHBoxLayout()
        header.addWidget(label("Settings", "title"))
        self.feedback = ElidedLabel()
        header.addWidget(self.feedback, 1)
        self.discard_button = Button("Discard", role="quiet")
        self.save_button = Button("Save changes", "check", role="primary", color="#FFFFFF")
        header.addWidget(self.discard_button)
        header.addWidget(self.save_button)
        layout.addLayout(header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        groups = QVBoxLayout(content)
        groups.setContentsMargins(0, 0, 0, 0)
        groups.setSpacing(10)
        self.scroll.setWidget(content)
        layout.addWidget(self.scroll, 1)

        appearance, grid = _group("UI scale", "display", span=1)
        self.ui_scale = _choice("UI scale", {s: "Auto" if s == "auto" else f"{s}%" for s in UI_SCALES}, numeric=True)
        self.ui_scale.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.ui_scale.setFixedWidth(round(135 * scale))
        grid.addWidget(label("Restart to apply scale changes.", "hint"), 1, 0)
        grid.addWidget(self.ui_scale, 0, 1, 2, 1)
        grid.setColumnStretch(0, 1)
        groups.addWidget(appearance)

        folders, grid = _group("Download folders", "folder")
        self.video_dir = self._path_field(grid, 1, "Video folder")
        self.music_dir = self._path_field(grid, 2, "Music folder")
        grid.setColumnStretch(1, 1)
        groups.addWidget(folders)

        defaults, self.defaults = _group("Download defaults", "settings")
        self.mode, self.audio_format = mode_choices("Default audio format")
        self.quality = _choice("Max quality", {None: "Best", **{n: f"{n}p" for n in QUALITIES}}, numeric=True)
        self.container = _choice("Container", {"mkv": "MKV (recommended)", "mp4": "MP4"})
        self.subtitles = _choice("Subtitles", SUBTITLE_LABELS)
        self.subtitles.currentTextChanged.connect(self.subtitles.setToolTip)
        self.sponsor = _choice("SponsorBlock", {preset.value: text for preset, text in SPONSORS.items()})
        speeds = {s: s for s in ("250K", "500K", "1M", "2M", "5M")}
        self.rate_limit = _choice("Speed limit", {"": "Unlimited", **speeds}, numeric=True)
        self.rate_limit.setEditable(True)
        self.rate_limit.setInsertPolicy(ComboBox.InsertPolicy.NoInsert)
        self.rate_limit.setToolTip("Choose a preset or type a custom byte rate such as 1.5M.")
        self._fields = []
        for field in (self.mode, self.quality, self.container, self.subtitles, self.sponsor, self.rate_limit):
            caption = label(field.accessibleName(), "field")
            caption.setBuddy(field)
            self._fields.append((caption, field))
        self._columns = 0
        self._arrange(3)
        self.mode.currentIndexChanged.connect(self._change_mode)
        groups.addWidget(defaults)

        cookies, grid = _group("Cookies", "lock")
        self.browser = _choice("Browser", {"": "None", **{name: name for name in VALID_BROWSERS}})
        grid.addWidget(label("Browser", "field"), 1, 0)
        grid.addWidget(self.browser, 1, 1)
        grid.addWidget(label("Cookie files take precedence.", "hint"), 1, 2, 1, 2)
        self.cookies_file = self._path_field(grid, 2, "Cookie file", file=True)
        self.cookies_file.setPlaceholderText("Optional cookies.txt")
        self.cookies_file.setClearButtonEnabled(True)
        grid.setColumnStretch(1, 1)
        groups.addWidget(cookies)
        groups.addStretch()

        self.discard_button.clicked.connect(self.reload)
        self.save_button.clicked.connect(self.save)
        controller.preferences_saved.connect(self._save_finished)
        controller.browser_remembered.connect(self._browser_remembered)
        for field in self.findChildren(ComboBox):
            field.currentTextChanged.connect(self._edited)
        for field in (self.video_dir, self.music_dir, self.cookies_file):
            field.textChanged.connect(self._edited)
        self.reload()

    def _arrange(self, columns: int) -> None:
        if self._columns == columns:
            return
        self._columns = columns
        for i, (caption, field) in enumerate(self._fields):
            row, col = divmod(i, columns)
            self.defaults.addWidget(caption, 1 + 2 * row, col)
            self.defaults.addWidget(field, 2 + 2 * row, col)
            if field is self.quality:
                self.quality_label = caption
                self.defaults.addWidget(self.audio_format, 2 + 2 * row, col)
        for i in range(3):
            self.defaults.setColumnStretch(i, int(i < columns))

    @Slot()
    def _change_mode(self) -> None:
        video = self.mode.currentData() == "video"
        field = self.quality if video else self.audio_format
        self.quality_label.setText(field.accessibleName())
        self.quality_label.setBuddy(field)
        self.quality.setVisible(video)
        self.audio_format.setVisible(not video)
        self.subtitles.setEnabled(video)
        self.container.setEnabled(video)
        mark = self.sponsor.findData(SponsorBlock.MARK.value)
        self.sponsor.model().item(mark).setEnabled(video)
        if not video and self.sponsor.currentIndex() == mark:
            self.sponsor.setCurrentIndex(0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_columns"):
            self._arrange(2 if self.width() < 710 * self._scale else 3)

    def _path_field(self, grid: QGridLayout, row: int, name: str, *, file: bool = False) -> QLineEdit:
        field = QLineEdit()
        field.setAccessibleName(name)
        browse = Button("Browse…")
        browse.setAccessibleName(f"Browse for {name.lower()}")

        def choose() -> None:
            choose_path(field, name, field.setText, scale=self._scale, file=file)

        browse.clicked.connect(choose)
        grid.addWidget(label(name, "field"), row, 0)
        grid.addWidget(field, row, 1, 1, 2)
        grid.addWidget(browse, row, 3)
        return field

    @Slot()
    def _edited(self) -> None:
        self.discard_button.setEnabled(True)
        self.feedback.clear()
        self.feedback.setToolTip("")

    @Slot(str)
    def _browser_remembered(self, browser: str) -> None:
        # An authentication retry can succeed while a settings draft is open.
        if self.browser.currentData() == self._saved_browser:
            with QSignalBlocker(self.browser):
                self.browser.setCurrentIndex(self.browser.findData(browser))
        self._saved_browser = browser

    @Slot()
    def reload(self) -> None:
        settings = self.controller.preferences()
        self._saved_browser = settings.cookies.browser
        self.video_dir.setText(str(settings.video_dir))
        self.music_dir.setText(str(settings.music_dir))
        self.cookies_file.setText(settings.cookies.file)
        restore_mode(self.mode, self.audio_format, settings.default_mode)
        for box, value in (
            (self.ui_scale, settings.ui_scale),
            (self.quality, settings.default_quality), (self.container, settings.container),
            (self.subtitles, settings.default_subtitles), (self.sponsor, settings.default_sponsorblock),
            (self.browser, settings.cookies.browser),
        ):
            if box.findData(value) < 0:
                # Preserve existing custom heights and browser profiles.
                box.addItem(f"{value}p" if box is self.quality else str(value), value)
            box.setCurrentIndex(box.findData(value))
        self._change_mode()
        self.rate_limit.setCurrentText(settings.rate_limit or "Unlimited")
        self.discard_button.setEnabled(False)
        self.feedback.clear()
        self.feedback.setToolTip("")

    @Slot()
    def save(self) -> None:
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
                video_dir=Path(video), music_dir=Path(music),
                cookies=CookieSettings(self.browser.currentData(), self.cookies_file.text().strip()),
                rate_limit=limit, container=self.container.currentData(),
                default_mode=selected_mode(self.mode, self.audio_format).value,
                default_quality=self.quality.currentData(),
                default_subtitles=self.subtitles.currentData(), default_sponsorblock=self.sponsor.currentData(),
                ui_scale=self.ui_scale.currentData(),
            ))
        except (ValueError, RuntimeError, OSError) as exc:
            self._save_finished(str(exc))
            return
        self.setEnabled(False)
        self.feedback.setText("Saving…")

    @Slot(str)
    def _save_finished(self, error: str) -> None:
        self.setEnabled(True)
        if error:
            self.feedback.setStyleSheet("color: #FF858B")
            self.feedback.setText(error)
            self.feedback.setToolTip(error)
            return
        self.reload()
        self.feedback.setStyleSheet("color: #56D364")
        self.feedback.setText("Settings saved")
        self.feedback.setToolTip("")
