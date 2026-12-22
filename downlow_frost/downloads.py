"""The Frost command bar, option strip and adapter to the shared job queue."""
from html import escape
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QLocale, QRectF, QSignalBlocker, QSize, Qt, QThreadPool, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication, QLinearGradient, QPainter
from PySide6.QtWidgets import QGridLayout, QLineEdit, QSizePolicy, QWidget

from downlow import DownloadMode, DownloadRequest, SponsorBlock, SubtitleTrack
from downlow.gui.controller import Job, JobState, QueueController
from downlow.gui.worker import InspectionResult

from . import native
from .activity import QueueView
from .dialogs import choose_path
from .icons import icon
from .source import SourceInput, compact_links
from .theme import TEXT, Appearance, tint
from .widgets import CheckBox, ElidedLabel, Segments, box, button, choices, frame, label, select

FORMATS = {"audio_mp3": "MP3", "audio_original": "Opus (Original)"}
QUALITY = {None: "Best", **{height: f"{height}p" for height in (2160, 1440, 1080, 720, 480)}}
PRESETS = {
    "off": "Off", "en_auto_fallback": "English (Auto fallback)",
    "en_manual": "English (Manual / SDH)", "en_auto": "English (Auto-generated)",
}
SPONSORS = {
    SponsorBlock.NONE: "Off", SponsorBlock.MARK: "Mark sponsors",
    SponsorBlock.SKIP: "Skip sponsors", SponsorBlock.DEEP: "Deep clean",
}


def _track_label(track: SubtitleTrack) -> str:
    name = track.name
    if not name or name == track.code:
        language = QLocale(track.code.split("-")[0]).language()
        name = QLocale.languageToString(language) if language != QLocale.Language.C else track.code
    suffix = " [Auto]" if track.is_auto else ""
    return f"{name}{suffix} ({track.code})"


class LinkInput(SourceInput):
    def __init__(self):
        super().__init__()
        self.setObjectName("url")
        self.setAccessibleName("Media URL or batch file")
        self.paste = button("Paste", "paste")
        self.paste.setParent(self)
        self.paste.setToolTip("Paste from clipboard")
        self.scan = QTimer(self)
        self.scan.setInterval(40)
        self.scan.timeout.connect(self.update)
        self._busy = False
        self._accent = "#F59E0B"
        self._inset = 5

    def fit(self, style: Appearance) -> None:
        self._accent = style.colors.accent
        self._inset = style.px(5)
        self.paste.adjustSize()
        self.setTextMargins(0, 0, self.paste.width() + self._inset, 0)
        self._place_paste()

    def _place_paste(self) -> None:
        self.paste.move(self.width() - self.paste.width() - self._inset, (self.height() - self.paste.height()) // 2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_paste()

    def scanning(self, busy: bool) -> None:
        self._busy = busy
        if busy and self.isVisible():
            self.scan.start()
        else:
            self.scan.stop()
        self.update()

    def hideEvent(self, event) -> None:
        self.scan.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.scanning(self._busy)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._busy:
            width = self.width()
            left = (monotonic() / 1.05 % 1 * 1.45 - .45) * width
            sweep = QLinearGradient(left, 0, left + .45 * width, 0)
            for pos, alpha in ((0., 0.), (.5, 1.), (1., 0.)):
                sweep.setColorAt(pos, tint(self._accent, alpha))
            with QPainter(self) as painter:
                painter.fillRect(QRectF(3, self.height() - 2, width - 6, 2), sweep)


class Downloads(QWidget):
    notice = Signal(str)
    _file_ready = Signal(object, str)

    def __init__(self, controller: QueueController, audio_format: str = "audio_mp3"):
        super().__init__()
        self.controller = controller
        self.appearance = Appearance()
        self._fetching: str | None = None
        self._snapshot: InspectionResult | None = None
        self._video = True
        self.audio_format = audio_format
        # Preserve the editable text even when a save completes before focus
        # leaves the field. The controller holds only committed paths.
        self._folder_overrides = {
            key: str(getattr(controller.settings, key))
            for key in ("video_dir", "music_dir")
            if getattr(controller.settings, key) != getattr(controller.preferences(), key)
        }
        self._layout = None
        self.closing = False
        layout = box(self, True)
        self.header = frame("header")
        self.command = box(self.header)
        self.source = LinkInput()
        self.fetch = button("Fetch", "fetch", "fetch", TEXT)
        self.fetch.setToolTip("Fetch title, available qualities, and all subtitle languages")
        self.download = button("Download", "download", "download", "#09090B")
        self.command.addWidget(self.source, 1)
        self.command.addWidget(self.fetch)
        self.command.addWidget(self.download)
        layout.addWidget(self.header)
        self.options = frame("options")
        self.options.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.grid = QGridLayout(self.options)
        self.mode = Segments("Mode", {"video": "Video", "audio": "Audio"})
        self.quality = choices("Quality", QUALITY)
        self.audio = choices("Format", FORMATS)
        self.subtitles = choices("Subtitles", PRESETS)
        self.sponsor = choices("SponsorBlock", {s.value: name for s, name in SPONSORS.items()})
        self.playlist = CheckBox("Playlist")
        self.playlist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quality_group, self.quality_label = self._group(self.quality)
        self.quality_group.layout().addWidget(self.audio, 1)
        self.sub_group, _ = self._group(self.subtitles)
        self.sponsor_group, _ = self._group(self.sponsor)
        self.path_line = QWidget()
        self.path_layout = box(self.path_line)
        self.hint = ElidedLabel()
        self.open_folder = button("", "quiet", "folder")
        self.open_folder.setAccessibleName("Open output folder")
        self.open_folder.setToolTip("Open output folder")
        self.folder = QLineEdit()
        self.folder.setPlaceholderText("Output folder")
        self.folder.setAccessibleName("Output folder")
        self.browse = button("Browse", "browse")
        self.reset = button("Reset", "reset")
        self.reset.setToolTip("Restore the saved download options and folders")
        self.path_layout.addWidget(self.reset)
        self.path_layout.addWidget(self.hint, 1)
        self.path_layout.addWidget(self.open_folder)
        self.path_layout.addWidget(self.folder, 2)
        self.path_layout.addWidget(self.browse)
        layout.addWidget(self.options)
        self.queue = QueueView(controller)
        layout.addWidget(self.queue, 1)

        self.source.paste.clicked.connect(self._paste)
        self.source.textChanged.connect(self._changed)
        self.source.returnPressed.connect(self._enqueue)
        self.source.feedback.connect(self.hint.setText)
        self.source.submitted.connect(self._submit)
        self.source.failed.connect(self.notice)
        self.folder.textChanged.connect(self._folder_changed)
        self.folder.editingFinished.connect(self._commit_path)
        self.browse.clicked.connect(self._choose_folder)
        self.open_folder.clicked.connect(self._open_folder)
        self.queue.open_result.connect(self._open_result)
        self._file_ready.connect(self._file_checked, Qt.ConnectionType.QueuedConnection)
        self.mode.changed.connect(self._set_mode)
        self.playlist.toggled.connect(self._invalidate_fetch)
        for combo in (self.quality, self.audio, self.subtitles, self.sponsor):
            combo.currentIndexChanged.connect(self._update_reset)
        self.reset.clicked.connect(self._reset_options)
        self.fetch.clicked.connect(self._inspect)
        self.download.clicked.connect(self._enqueue)
        controller.download_defaults_changed.connect(self.apply_defaults)
        controller.inspection_ready.connect(self._inspected)
        controller.job_changed.connect(self._job_changed)
        controller.tools_ready.connect(self._tools_ready)
        self.apply_defaults()

    @staticmethod
    def _group(field):
        group = QWidget()
        line = box(group)
        caption = label(field.accessibleName().upper(), "eyebrow")
        caption.setBuddy(field)
        line.addWidget(caption)
        line.addWidget(field, 1)
        return group, caption

    def fit(self, appearance: Appearance) -> None:
        self.appearance = appearance
        p = appearance.px
        self.command.setContentsMargins(p(20), p(14), p(20), p(14))
        self.command.setSpacing(p(10))
        self.source.fit(appearance)
        for item in (self.download, self.fetch, self.open_folder):
            item.setIconSize(QSize(p(15), p(15)))
        self.grid.setContentsMargins(p(20), p(10), p(20), p(11))
        self.grid.setHorizontalSpacing(p(14))
        self.grid.setVerticalSpacing(p(10))
        for group in (self.quality_group, self.sponsor_group, self.sub_group):
            group.layout().setSpacing(p(8))
        self.quality_group.setMinimumWidth(p(164 if self._video else 190))
        self.path_layout.setSpacing(p(6))
        self.folder.setMinimumWidth(p(170))
        self.folder.setMaximumWidth(p(380))
        self.queue.fit(appearance)
        self._layout = None
        self._arrange()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        width = self.width() / self.appearance.zoom
        wide, narrow = width >= 962, width < 680
        if self._layout == (wide, narrow):
            return
        self._layout = (wide, narrow)
        self.source.setPlaceholderText("Paste a media URL…" if narrow else "Paste a YouTube or media URL...")
        p = self.appearance.px
        self.sponsor_group.setMinimumWidth(p(222))
        for column in range(5):
            self.grid.setColumnStretch(column, 0)
        while self.grid.count():
            self.grid.takeAt(0)
        if wide:
            self.grid.setColumnStretch(2, 1)
            for col, item in enumerate((self.mode, self.quality_group, self.sub_group, self.sponsor_group, self.playlist)):
                self.grid.addWidget(item, 0, col)
            self.grid.addWidget(self.path_line, 1, 0, 1, 5)
        else:
            self.grid.setColumnStretch(1, 1)
            self.grid.addWidget(self.mode, 0, 0)
            self.grid.addWidget(self.quality_group, 0, 1, 1, 2)
            self.grid.addWidget(self.playlist, 0, 3)
            self.grid.addWidget(self.sub_group, 1, 0, 1, 2)
            self.grid.addWidget(self.sponsor_group, 1, 2, 1, 2)
            self.grid.addWidget(self.path_line, 2, 0, 1, 4)
        self.options.updateGeometry()

    def _default_audio(self) -> str:
        mode = self.controller.preferences().default_mode
        if mode == "video":
            return self.audio_format
        return mode if mode in FORMATS else "audio_mp3"

    @Slot(str)
    def set_audio_default(self, value: str) -> None:
        self.audio_format = value
        select(self.audio, self._default_audio())
        self._update_reset()

    @Slot()
    def apply_defaults(self) -> None:
        saved = self.controller.preferences()
        for key, text in tuple(self._folder_overrides.items()):
            if text == str(getattr(saved, key)):
                del self._folder_overrides[key]
        if self._snapshot and self._snapshot.cookies != self.controller.settings.cookies:
            self._invalidate_fetch()
        with QSignalBlocker(self.playlist):
            self.playlist.setChecked(False)
        select(self.audio, self._default_audio())
        select(self.sponsor, saved.default_sponsorblock)
        self._video_choices(saved.default_subtitles, saved.default_quality)
        self._set_mode("video" if saved.default_mode == "video" else "audio")

    @Slot()
    def _reset_options(self) -> None:
        saved = self.controller.preferences()
        self._folder_overrides.clear()
        self.controller.set_output_dir(DownloadMode.VIDEO, saved.video_dir)
        self.controller.set_output_dir(DownloadMode.AUDIO_MP3, saved.music_dir)
        self.apply_defaults()

    @Slot()
    def _update_reset(self) -> None:
        saved = self.controller.preferences()
        video = saved.default_mode == "video"
        quality, subtitle = saved.default_quality, saved.default_subtitles
        if self._snapshot:
            meta = self._snapshot.metadata
            quality = meta.resolve_height(quality)
            subtitle = meta.preferred_subtitle(subtitle)
        sponsor = saved.default_sponsorblock
        if not video and sponsor == SponsorBlock.MARK.value:
            sponsor = SponsorBlock.NONE.value
        self.reset.setEnabled(bool(
            self._folder_overrides or self.playlist.isChecked() or self._video != video
            or self.audio.currentData() != self._default_audio()
            or self.quality.currentData() != quality or self.subtitles.currentData() != subtitle
            or self.sponsor.currentData() != sponsor
        ))

    @Slot()
    def _tools_ready(self) -> None:
        self.sponsor.setEnabled(bool(self.controller.tools.ffmpeg))
        self._busy(bool(self._fetching))

    @Slot(str)
    def _set_mode(self, mode: str) -> None:
        self._video = mode == "video"
        self.mode.choose(mode)
        self.quality_group.setMinimumWidth(self.appearance.px(164 if self._video else 190))
        self.quality_label.setText("QUALITY" if self._video else "FORMAT")
        self.quality_label.setBuddy(self.quality if self._video else self.audio)
        self.quality.setVisible(self._video)
        self.audio.setVisible(not self._video)
        mark = self.sponsor.findData(SponsorBlock.MARK.value)
        self.sponsor.model().item(mark).setEnabled(self._video)
        if not self._video and self.sponsor.currentIndex() == mark:
            self.sponsor.setCurrentIndex(0)
        self.sponsor.setEnabled(bool(self.controller.tools.ffmpeg))
        key = "video_dir" if self._video else "music_dir"
        text = self._folder_overrides.get(key, str(getattr(self.controller.preferences(), key)))
        if self.folder.text() != text:
            self.folder.setText(text)
        if text.strip():
            self.queue.disk_space(Path(text.strip()))
        if not self._video and self._fetching:
            self._invalidate_fetch()
        else:
            self._busy(bool(self._fetching))
        self._update_reset()

    def _mode(self) -> DownloadMode:
        return DownloadMode.VIDEO if self._video else DownloadMode(self.audio.currentData())

    @Slot(str)
    def _folder_changed(self, text: str) -> None:
        key = "video_dir" if self._video else "music_dir"
        if text == str(getattr(self.controller.preferences(), key)):
            self._folder_overrides.pop(key, None)
        else:
            self._folder_overrides[key] = text
        self.folder.setToolTip("<qt>" + escape(text) + "</qt>")
        self._update_reset()

    @Slot()
    def _paste(self) -> None:
        text = QGuiApplication.clipboard().text().strip()
        if text:
            self.source.setText(compact_links(text))
        else:
            self.notice.emit("The clipboard contains no text.")
        self.source.setFocus()

    def _commit_path(self) -> bool:
        raw = self.folder.text().strip()
        if not raw:
            self.notice.emit("Enter an output folder or choose Browse.")
            return False
        try:
            mode = self._mode()
            self.controller.set_output_dir(mode, Path(raw))
        except (ValueError, OSError, RuntimeError) as exc:
            self.notice.emit(str(exc))
            return False
        path = self.controller.output_dir(mode)
        if self.folder.text() != str(path):
            self.folder.setText(str(path))
        self.queue.disk_space(path)
        return True

    @Slot()
    def _choose_folder(self) -> None:
        def selected(path: str) -> None:
            self.folder.setText(path)
            self._commit_path()
        choose_path(self.folder, "Choose output folder", selected, scale=self.appearance.zoom)

    @Slot()
    def _open_folder(self) -> None:
        if self._commit_path():
            self._request_file(self.controller.output_dir(self._mode()), "folder")

    @Slot(object, bool)
    def _open_result(self, job: Job, file: bool) -> None:
        files = job.result.output_files
        if not files:
            self._request_file(job.request.destination, "folder")
            return
        self._request_file(files[0], "open" if file else "reveal")

    def _request_file(self, path: Path, action: str) -> None:
        # Mounts, file managers and D-Bus may all take time to respond.
        def check() -> None:
            target = path
            error = ""
            try:
                if action == "folder":
                    if not path.is_dir():
                        error = "Output folder not found. New folders are created on download."
                elif not path.is_file():
                    error = "File no longer exists — it may have been moved or deleted."
                elif action == "reveal":
                    target = None if native.reveal_file(path.absolute()) else path.parent
                elif path.suffix.lower() not in {
                    ".mp4", ".m4v", ".mkv", ".mov", ".webm", ".avi", ".flv", ".ts", ".3gp",
                    ".mp3", ".opus", ".ogg", ".oga", ".aac", ".m4a", ".wav", ".flac", ".weba",
                }:
                    error = "Open the folder to review this file type."
            except (OSError, ValueError, RuntimeError) as exc:
                error = str(exc)
            if not self.closing:
                self._file_ready.emit(target, error)

        QThreadPool.globalInstance().start(check)

    @Slot(object, str)
    def _file_checked(self, path: Path | None, error: str) -> None:
        if self.closing:
            return
        if error:
            self.notice.emit(error)
        elif path is not None:
            self._open(path)

    def _open(self, path: Path) -> None:
        try:
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.absolute()))):
                return
        except (OSError, ValueError, RuntimeError) as exc:
            self.notice.emit(str(exc))
            return
        self.notice.emit(f"Could not open {path.name or path}.")

    def _fetch_url(self) -> str | None:
        return self.source.video_url() if self._video and not self.playlist.isChecked() else None

    @Slot()
    def _changed(self) -> None:
        if self._snapshot or self._fetching or not self.source.text():
            self._invalidate_fetch()
        else:
            self.fetch.setEnabled(self.controller.engine is not None and bool(self._fetch_url()))

    @Slot()
    def _invalidate_fetch(self) -> None:
        if self._fetching:
            previous, self._fetching = self._fetching, None
            self.controller.cancel(previous)
        if self._snapshot:
            height = self.quality.currentData()
            if height == self._snapshot.metadata.resolve_height(self._quick_height):
                height = self._quick_height
            self._snapshot = None
            self._video_choices(self._quick_preset, height)
        self.source.cancel_submission()
        self.hint.clear()
        self.hint.setToolTip("")
        self._busy(False)
        self._update_reset()

    def _video_choices(self, preset: str, height: int | None) -> None:
        # Exact tracks belong to one URL. Keep the quick choices for the
        # next link and read them again if the user edits them during Fetch.
        self._quick_preset, self._quick_height = preset, height
        for field in (self.quality, self.subtitles):
            if field.view().isVisible():
                field.hidePopup()
        with QSignalBlocker(self.quality), QSignalBlocker(self.subtitles):
            self.quality.clear()
            self.subtitles.clear()
            if self._snapshot:
                meta = self._snapshot.metadata
                self.quality.addItem("Best", None)
                for opt in meta.resolutions:
                    text = f"{opt.height}p"
                    if opt.label and text != opt.label:
                        text += f" ({opt.label})"
                    self.quality.addItem(text, opt.height)
                self._set_quality(meta.resolve_height(height))
                self.subtitles.addItem("Off", None)
                preferred = meta.preferred_subtitle(preset)
                for i, track in enumerate(meta.subtitle_tracks, 1):
                    self.subtitles.addItem(_track_label(track), track)
                    if track == preferred:
                        self.subtitles.setCurrentIndex(i)
            else:
                for value, text in QUALITY.items():
                    self.quality.addItem(text, value)
                self._set_quality(height)
                for key, text in PRESETS.items():
                    self.subtitles.addItem(text, key)
                select(self.subtitles, preset)
        self.quality.setToolTip(self.quality.currentText())
        self.subtitles.setToolTip(
            "<qt>" + escape(self.subtitles.currentText()) + "</qt>" if self._snapshot
            else "Click Fetch for all video languages."
        )
        self._update_reset()

    def _set_quality(self, height: int | None) -> None:
        if height and self.quality.findData(height) < 0:
            self.quality.addItem(f"{height}p", height)
        select(self.quality, height)

    def _busy(self, fetching: bool) -> None:
        self.source.scanning(fetching)
        self.fetch.setText("Cancel" if fetching else "Fetch")
        self.fetch.setToolTip("Cancel fetch" if fetching else "Fetch title, available qualities, and all subtitle languages")
        self.fetch.setIcon(icon("stop" if fetching else "fetch", TEXT))
        ready = self.controller.engine is not None
        self.fetch.setEnabled(fetching or (ready and bool(self._fetch_url())))
        self.download.setEnabled(ready and not fetching)
        self.quality.setEnabled(self._video)
        self.subtitles.setEnabled(self._video)

    @Slot()
    def _inspect(self) -> None:
        if self._fetching:
            self.controller.cancel(self._fetching)
            return
        url = self._fetch_url()
        if not url or self.closing:
            return
        self._invalidate_fetch()
        self._busy(True)
        self.hint.setText("Fetch queued" if self.controller.busy else "Fetching…")
        self._fetching = self.controller.inspect(url)

    @Slot(InspectionResult)
    def _inspected(self, result: InspectionResult) -> None:
        if result.job_id != self._fetching or result.url != self._fetch_url():
            return
        self._snapshot = result
        meta = result.metadata
        self._video_choices(self.subtitles.currentData(), self.quality.currentData())
        self.hint.setText(" ".join(meta.title.splitlines()) or "Video fetched")
        self.hint.setToolTip("<qt>" + escape(self.hint.text()) + "</qt>")
        count = len(meta.subtitle_tracks)
        self.notice.emit(f"Fetched {count} subtitle track" + ("" if count == 1 else "s"))

    @Slot()
    def _enqueue(self) -> None:
        if not self.closing and self.download.isEnabled():
            self.source.submit()

    @Slot(tuple)
    def _submit(self, targets: tuple[str, ...]) -> None:
        if self.closing or self._fetching:
            return
        if not self._commit_path():
            return
        settings = self.controller.settings
        cookies, title, tracks = settings.cookies, "", ()
        preset = "off"
        if self._snapshot:
            if targets != (self._snapshot.url,):
                self._invalidate_fetch()
                self.notice.emit("The link changed. Fetch again to choose tracks.")
                return
            cookies, title = self._snapshot.cookies, self._snapshot.metadata.title
            track = self.subtitles.currentData()
            if self._video and isinstance(track, SubtitleTrack):
                tracks = (track,)
        elif self._video:
            preset = self.subtitles.currentData()
        mode = self._mode()
        destination = self.controller.output_dir(mode)
        sponsor = SponsorBlock(self.sponsor.currentData()) if self.sponsor.isEnabled() else SponsorBlock.NONE
        for url in targets:
            request = DownloadRequest(
                (url,), destination, mode, playlist=self.playlist.isChecked(),
                quality=self.quality.currentData() if self._video else None, subtitles=tracks, subtitle_preset=preset,
                sponsorblock=sponsor, cookies=cookies, rate_limit=settings.rate_limit, container=settings.container,
            )
            self.controller.enqueue(request, title=title)
        self.source.clear()
        self.source.setFocus()

    @Slot(Job)
    def _job_changed(self, job: Job) -> None:
        if job.job_id != self._fetching:
            return
        if not job.result:
            self.hint.setText(job.state.value + "…")
            self.fetch.setEnabled(job.cancellable)
            return
        self._fetching = None
        if job.state is JobState.COMPLETED and self._snapshot:
            self._busy(False)
        else:
            self._invalidate_fetch()
            self.hint.setText(job.error.message if job.error else "Fetch cancelled")
            if job.error:
                self.notice.emit(job.error.message)
