"""Inline editor for desktop appearance and shared engine preferences."""
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QDir, QSignalBlocker, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QGridLayout, QLineEdit, QScrollArea, QWidget

from downlow import CookieSettings, SponsorBlock
from downlow.config import VALID_BROWSERS, valid_rate_limit
from downlow.gui.controller import QueueController
from downlow.gui.dialogs import choose_path
from downlow.gui.settings_page import SPONSORS
from downlow.gui.style import ComboBox, ElidedLabel, label

from .downloads import FORMATS, PRESETS, QUALITY
from .theme import SCALES, Appearance
from .widgets import FrostSlider, box, button, choices, frame, select


class Preferences(QWidget):
    zoom_changed = Signal(int)
    saved = Signal(str)
    discarded = Signal()
    notice = Signal(str)

    def __init__(self, controller: QueueController, audio_format: str, appearance: Appearance = Appearance()):
        super().__init__()
        self.controller = controller
        self.audio_format = audio_format
        self.appearance = appearance
        self.saving = False
        self.sections = []
        self._compact = None
        layout = box(self, True)
        self.header = frame("settingsHeader")
        self.head = box(self.header, gap=9)
        titles = QWidget()
        titles_layout = box(titles, True, 2)
        titles_layout.addWidget(label("Settings", "title"))
        self.hint = ElidedLabel("Preview scale and frost live. Save to keep your changes.", "description")
        titles_layout.addWidget(self.hint)
        self.discard = button("Discard")
        self.save = button("Save changes", "primary")
        self.confirmation = label("Saved", "saved")
        self.confirmation.hide()
        self._dismiss = QTimer(self, singleShot=True, interval=2400)
        self._dismiss.timeout.connect(self.confirmation.hide)
        self.head.addWidget(titles, 1)
        self.head.addWidget(self.confirmation)
        self.head.addWidget(self.discard)
        self.head.addWidget(self.save)
        layout.addWidget(self.header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.groups = box(self.content, True)
        self.scroll.setWidget(self.content)
        layout.addWidget(self.scroll, 1)

        self.display = self._section("UI Scale & Frost", "Adjust workspace size and glass depth.")
        self.scale = choices("UI scale", {n: f"{n}%" for n in SCALES})
        self.frost = FrostSlider()
        select(self.scale, appearance.scale)
        self.frost.sync(appearance)
        self.frost_label = label("FROST", "eyebrow")
        self.frost_label.setBuddy(self.frost)
        self.display.addWidget(self.scale, 0, 0)
        self.display.addWidget(self.frost_label, 0, 1)
        self.display.addWidget(self.frost, 0, 2)
        self.display.setColumnStretch(2, 1)

        paths = self._section("Download Folders", "Default destinations for video and audio.")
        self.video = self._path(paths, 0, "Video", "Video folder")
        self.music = self._path(paths, 1, "Music", "Music folder")

        self.defaults = self._section("Download Defaults", "Applied before Fetch or direct queue.")
        self.mode = choices("Default mode", {"video": "Video", "audio": "Audio"})
        self.audio = choices("Audio format", FORMATS)
        self.subtitles = choices("Subtitle preset", PRESETS)
        self.quality = choices("Max quality", QUALITY)
        self.container = choices("Container", {"mkv": "MKV (recommended)", "mp4": "MP4"})
        self.sponsor = choices("SponsorBlock", {key.value: name for key, name in SPONSORS.items()})
        self.rate = choices("Speed limit", {"": "Unlimited", **{v: v for v in ("250K", "500K", "1M", "2M", "5M")}})
        self.rate.setEditable(True)
        self.rate.setInsertPolicy(ComboBox.InsertPolicy.NoInsert)
        self.rate.setToolTip("Choose a limit or enter a value such as 1.5M.")
        self.default_fields = []
        for field in (self.mode, self.audio, self.subtitles, self.quality, self.container, self.sponsor, self.rate):
            group = QWidget()
            items = box(group, True, 4)
            caption = label(field.accessibleName().upper(), "eyebrow")
            caption.setBuddy(field)
            items.addWidget(caption)
            items.addWidget(field)
            self.default_fields.append(group)

        cookies = self._section("Browser Cookies", "A cookie file takes precedence over the browser.")
        self.browser = choices("Browser", {"": "None", **{name: name for name in VALID_BROWSERS}})
        cookies.addWidget(label("Browser", "field"), 0, 0)
        cookies.addWidget(self.browser, 0, 1, 1, 2)
        self.file = self._path(cookies, 1, "File", "Cookie file", file=True)
        self.file.setPlaceholderText("Optional cookies.txt")
        self.groups.addStretch()

        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.scale.currentIndexChanged.connect(lambda: self.zoom_changed.emit(self.scale.currentData()))
        self.discard.clicked.connect(self._discard)
        self.save.clicked.connect(self._save)
        controller.preferences_saved.connect(self._saved)
        controller.browser_remembered.connect(self._browser_changed)
        self.reload()
        for field in (self.mode, self.audio, self.subtitles, self.quality, self.container,
                      self.sponsor, self.browser, self.scale):
            field.currentIndexChanged.connect(self._sync_actions)
        for edit in (self.video, self.music, self.file):
            edit.textChanged.connect(self._sync_actions)
        self.rate.currentTextChanged.connect(self._sync_actions)
        self.frost.valueChanged.connect(self._sync_actions)

    def _section(self, name: str, explanation: str) -> QGridLayout:
        area = frame("section")
        layout = QGridLayout(area)
        heading = QWidget()
        titles = box(heading, True, 4)
        titles.addWidget(label(name, "sectionTitle"))
        desc = label(explanation, "description")
        desc.setWordWrap(True)
        titles.addWidget(desc)
        fields = QWidget()
        grid = QGridLayout(fields)
        grid.setContentsMargins(0, 0, 0, 0)
        self.sections.append((layout, heading, fields, grid))
        self.groups.addWidget(area)
        return grid

    def _path(self, grid: QGridLayout, row: int, caption: str, name: str, *, file: bool = False) -> QLineEdit:
        field = QLineEdit()
        field.setAccessibleName(name)
        title = label(caption, "field")
        title.setBuddy(field)
        browse = button("Browse")
        browse.setAccessibleName("Browse for " + name.lower())
        browse.clicked.connect(lambda: choose_path(
            field, name, lambda path: field.setText(QDir.toNativeSeparators(path)),
            scale=self.appearance.zoom, file=file,
        ))
        grid.addWidget(title, row, 0)
        grid.addWidget(field, row, 1)
        grid.addWidget(browse, row, 2)
        grid.setColumnStretch(1, 1)
        return field

    def fit(self, appearance: Appearance) -> None:
        self.appearance = appearance
        p = appearance.px
        self.head.setContentsMargins(p(24), p(14), p(24), p(14))
        self.head.setSpacing(p(8))
        self.display.setColumnMinimumWidth(0, p(144))
        self.frost.sync(appearance)
        with QSignalBlocker(self.scale):
            select(self.scale, appearance.scale)
        self._compact = None
        self._arrange()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        p = self.appearance.px
        compact = self.width() < p(933)
        columns = 2 if self.width() < p(722) else 3
        if self._compact == (compact, columns):
            return
        self._compact = (compact, columns)
        self.hint.setVisible(self.width() >= p(722))
        for layout, heading, fields, grid in self.sections:
            layout.setContentsMargins(p(24), p(16), p(24), p(16))
            layout.setSpacing(p(12 if compact else 16))
            layout.setColumnMinimumWidth(0, 0 if compact else p(220))
            layout.setColumnStretch(0, int(compact))
            layout.setColumnStretch(1, int(not compact))
            layout.removeWidget(heading)
            layout.removeWidget(fields)
            layout.addWidget(heading, 0, 0, Qt.AlignmentFlag.AlignTop)
            layout.addWidget(fields, int(compact), int(not compact))
            grid.setSpacing(p(12))
            if grid not in (self.defaults, self.display):
                grid.setColumnMinimumWidth(0, p(64))
        for index, field in enumerate(self.default_fields):
            self.defaults.removeWidget(field)
            self.defaults.addWidget(field, index // columns, index % columns)
        for index in range(3):
            self.defaults.setColumnStretch(index, (29, 31, 40)[index] if index < columns else 0)

    def reload(self) -> None:
        prefs = self.controller.preferences()
        self._last_browser = prefs.cookies.browser
        self.video.setText(str(prefs.video_dir))
        self.music.setText(str(prefs.music_dir))
        self.file.setText(QDir.toNativeSeparators(prefs.cookies.file))
        for field, value in ((self.browser, self._last_browser), (self.quality, prefs.default_quality)):
            if value is not None and field.findData(value) < 0:
                field.addItem(str(value) + ("p" if field is self.quality else ""), value)
            select(field, value)
        select(self.mode, "video" if prefs.default_mode == "video" else "audio")
        audio = self.audio_format if prefs.default_mode == "video" else prefs.default_mode
        select(self.audio, audio if audio in FORMATS else "audio_mp3")
        select(self.container, prefs.container)
        select(self.subtitles, prefs.default_subtitles)
        select(self.sponsor, prefs.default_sponsorblock)
        self.rate.setCurrentIndex(self.rate.findData(prefs.rate_limit))
        self.rate.setCurrentText(prefs.rate_limit or "Unlimited")
        self._mode_changed()
        self._baseline = self._values()
        self._sync_actions()

    def _rate_limit(self) -> str:
        rate = self.rate.currentText().strip()
        return "" if rate.lower() == "unlimited" else rate

    def _values(self) -> dict:
        return dict(
            video=self.video.text().strip(), music=self.music.text().strip(), file=self.file.text().strip(),
            mode=self.mode.currentData(), audio=self.audio.currentData(), quality=self.quality.currentData(),
            subtitles=self.subtitles.currentData(), container=self.container.currentData(),
            sponsor=self.sponsor.currentData(), browser=self.browser.currentData(), rate=self._rate_limit(),
            scale=self.scale.currentData(), frost=self.frost.value(),
        )

    @Slot()
    def _sync_actions(self) -> None:
        dirty = self._values() != self._baseline
        self.save.setEnabled(dirty and not self.saving)
        self.discard.setEnabled(dirty and not self.saving)
        if dirty:
            self.confirmation.hide()

    @Slot()
    def _mode_changed(self) -> None:
        video = self.mode.currentData() == "video"
        for field in (self.subtitles, self.quality, self.container):
            field.setEnabled(video)
        mark = self.sponsor.findData(SponsorBlock.MARK.value)
        self.sponsor.model().item(mark).setEnabled(video)
        if not video and self.sponsor.currentIndex() == mark:
            self.sponsor.setCurrentIndex(0)

    @Slot(str)
    def _browser_changed(self, browser: str) -> None:
        if self.browser.currentData() == self._last_browser:
            with QSignalBlocker(self.browser):
                select(self.browser, browser)
        self._last_browser = browser
        self._baseline["browser"] = browser
        self._sync_actions()

    @Slot()
    def _discard(self) -> None:
        self.discarded.emit()
        self.reload()

    @Slot()
    def _save(self) -> None:
        rate = self._rate_limit()
        if not valid_rate_limit(rate):
            self.rate.setFocus()
            self.notice.emit("Enter a positive speed such as 500K or 1.5M, or choose Unlimited.")
            return
        video, music = self.video.text().strip(), self.music.text().strip()
        if not video or not music:
            (self.music if video else self.video).setFocus()
            self.notice.emit("Choose both a video and a music folder.")
            return
        prefs = replace(
            self.controller.preferences(), video_dir=Path(video), music_dir=Path(music),
            default_mode="video" if self.mode.currentData() == "video" else self.audio.currentData(),
            default_quality=self.quality.currentData(), default_subtitles=self.subtitles.currentData(),
            default_sponsorblock=self.sponsor.currentData(), container=self.container.currentData(),
            rate_limit=rate, cookies=CookieSettings(
                self.browser.currentData(), QDir.toNativeSeparators(self.file.text().strip()),
            ),
        )
        self.saving = True
        self.setEnabled(False)
        self.save.setText("Saving…")
        self.controller.save_preferences(prefs)

    @Slot(str)
    def _saved(self, error: str) -> None:
        self.saving = False
        self.setEnabled(True)
        self.save.setText("Save changes")
        if error:
            self._sync_actions()
            self.notice.emit(error)
            return
        self.audio_format = self.audio.currentData()
        self.reload()
        self.saved.emit(self.audio_format)
        self.confirmation.show()
        self._dismiss.start()
