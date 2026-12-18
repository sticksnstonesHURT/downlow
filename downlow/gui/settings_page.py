"""Editable desktop preferences in the main window, independent of running jobs."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Slot
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from downlow import CookieSettings, Settings, SponsorBlock
from downlow.config import UI_SCALES, VALID_BROWSERS, valid_rate_limit

from .controller import QueueController
from .job_card import MODES
from .style import ACCENT, Button, ComboBox, ElidedLabel, LineEdit, icon, label

QUALITIES = (2160, 1440, 1080, 720, 480)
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


class SettingsPage(QWidget):
    def __init__(self, controller: QueueController):
        super().__init__()
        self.controller = controller
        self._dirty = False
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
        self.ui_scale.setFixedWidth(135)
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
        self.mode = _choice("Mode", {m.value: name for m, name in MODES.items()})
        self.quality = _choice("Max quality", {None: "Best", **{n: f"{n}p" for n in QUALITIES}}, numeric=True)
        self.container = _choice("Container", {"mkv": "MKV (recommended)", "mp4": "MP4"})
        self.subtitles = _choice("Subtitles", {"off": "Off", "en": "English"})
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
        for i in range(3):
            self.defaults.setColumnStretch(i, int(i < columns))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange(2 if self.width() < 710 else 3)

    def _path_field(self, grid: QGridLayout, row: int, name: str, *, file: bool = False) -> LineEdit:
        field = LineEdit()
        field.setAccessibleName(name)
        browse = Button("Browse…")
        browse.setAccessibleName(f"Browse for {name.lower()}")

        def choose() -> None:
            if file:
                path, _ = QFileDialog.getOpenFileName(self, name, field.text(), "Text files (*.txt);;All files (*)")
            else:
                path = QFileDialog.getExistingDirectory(self, name, field.text())
            if path:
                field.setText(path)

        browse.clicked.connect(choose)
        grid.addWidget(label(name, "field"), row, 0)
        grid.addWidget(field, row, 1, 1, 2)
        grid.addWidget(browse, row, 3)
        return field

    @Slot()
    def _edited(self) -> None:
        self._dirty = True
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

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._dirty:
            self.reload()

    @Slot()
    def reload(self) -> None:
        settings = self.controller.preferences()
        self._saved_browser = settings.cookies.browser
        self.video_dir.setText(str(settings.video_dir))
        self.music_dir.setText(str(settings.music_dir))
        self.cookies_file.setText(settings.cookies.file)
        for box, value in (
            (self.ui_scale, settings.ui_scale), (self.mode, settings.default_mode),
            (self.quality, settings.default_quality), (self.container, settings.container),
            (self.subtitles, settings.default_subtitles), (self.sponsor, settings.default_sponsorblock),
            (self.browser, settings.cookies.browser),
        ):
            if box.findData(value) < 0:
                # Preserve existing custom heights and browser profiles.
                box.addItem(f"{value}p" if box is self.quality else str(value), value)
            box.setCurrentIndex(box.findData(value))
        self.rate_limit.setCurrentText(settings.rate_limit or "Unlimited")
        self._dirty = False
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
                video_dir=Path(video).expanduser(), music_dir=Path(music).expanduser(),
                cookies=CookieSettings(self.browser.currentData(), self.cookies_file.text().strip()),
                rate_limit=limit, container=self.container.currentData(),
                default_mode=self.mode.currentData(), default_quality=self.quality.currentData(),
                default_subtitles=self.subtitles.currentData(), default_sponsorblock=self.sponsor.currentData(),
                ui_scale=self.ui_scale.currentData(),
            ))
        except (ValueError, RuntimeError, OSError) as exc:
            self.feedback.setStyleSheet("color: #FF858B")
            self.feedback.setText(str(exc))
            self.feedback.setToolTip(str(exc))
            return
        self._saved_browser = self.browser.currentData()
        self._dirty = False
        self.discard_button.setEnabled(False)
        self.feedback.setStyleSheet("color: #56D364")
        self.feedback.setText("Settings saved")
        self.feedback.setToolTip("")
