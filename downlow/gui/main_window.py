"""Desktop adapter for the shared download engine."""
from pathlib import Path

from PySide6.QtCore import QLocale, QSignalBlocker, QSize, Qt, QUrl, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QLineEdit, QMainWindow, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from downlow import DownloadMode, DownloadRequest, SponsorBlock, SubtitleTrack

from .activity import Activity
from .controller import Job, JobState, QueueController
from .dialogs import CookieDialog, DetailsDialog, choose_path
from .navigation import Rail
from .settings_page import (
    QUALITIES, SPONSORS, SUBTITLE_LABELS, SettingsPage, mode_choices, restore_mode, selected_mode,
)
from .source import SourceInput
from .style import ACCENT, AMBER, Button, ComboBox, ElidedLabel, apply_theme, icon, label
from .worker import CookiePrompt, InspectionRequest, InspectionResult


def _track_label(track: SubtitleTrack) -> str:
    name = track.name
    if not name or name == track.code:
        language = QLocale(track.code.split("-")[0]).language()
        name = QLocale.languageToString(language) if language != QLocale.Language.C else track.code
    suffix = " [Auto]" if track.is_auto else ""
    return f"{name}{suffix} ({track.code})"


class MainWindow(QMainWindow):
    def __init__(self, controller: QueueController | None = None):
        super().__init__()
        self.controller = controller or QueueController(parent=self)
        self._inspecting: str | None = None
        self._snapshot: InspectionResult | None = None
        self._cookie_dialog: CookieDialog | None = None
        self._closing = False
        self._automatic_folder = ""
        self.setWindowTitle("Downlow")
        self.setWindowIcon(icon("download", ACCENT))
        self._layout_key = None
        self._scale = apply_theme(self, ui_scale=self.controller.settings.ui_scale)
        self.setMinimumSize(QSize(680, 458) * self._scale)
        # Qt reports logical pixels, including on monitors with fractional scaling.
        screen = QGuiApplication.primaryScreen()
        initial = QSize(1040, 700)
        if self.controller.settings.ui_scale != "auto":
            initial = initial * self._scale
        if screen:
            initial = initial.boundedTo(screen.availableGeometry().size() * 0.85)
        self.resize(initial.expandedTo(self.minimumSize()))

        root = QWidget()
        self.setCentralWidget(root)
        shell = QHBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        self.rail = Rail(self._scale)
        self.downloads_button = self.rail.downloads
        self.settings_button = self.rail.settings
        shell.addWidget(self.rail)
        self.content = QHBoxLayout()
        shell.addLayout(self.content, 1)
        self.pages = QStackedWidget()
        self.pages.setMaximumWidth(self._px(1120))
        self.content.addStretch()
        self.content.addWidget(self.pages, 1)
        self.content.addStretch()
        self.downloads_page = QWidget()
        self.workspace = QVBoxLayout(self.downloads_page)
        self.workspace.setContentsMargins(0, 0, 0, 0)
        self.workspace.addLayout(self._header())
        self.panel = self._options()
        self.workspace.addWidget(self.panel)
        self.activity = Activity()
        self.workspace.addWidget(self.activity, 1)
        self.settings_page = SettingsPage(self.controller, self._scale)
        self.pages.addWidget(self.downloads_page)
        self.pages.addWidget(self.settings_page)
        self.downloads_button.clicked.connect(self._downloads)
        self.settings_button.clicked.connect(self._settings)
        self.controller.download_defaults_changed.connect(self._apply_defaults)
        self._fit_workspace()
        self.controller.tools_ready.connect(self._tools_ready)

        self.activity.cancel_requested.connect(self.controller.cancel)
        self.activity.retry_requested.connect(self.controller.retry)
        self.activity.open_requested.connect(self._open_result)
        self.activity.details_requested.connect(self._details)
        self.activity.clear_button.clicked.connect(self._clear_finished)
        self.controller.job_changed.connect(self._job_changed)
        self.controller.jobs_removed.connect(self.activity.remove_jobs)
        self.controller.inspection_ready.connect(self._inspected)
        self.controller.cookie_requested.connect(self._ask_cookies)
        self.controller.notice.connect(self._notice)
        self.controller.idle.connect(self._idle)
        for job in self.controller.jobs.values():
            self._job_changed(job)
        if self.controller.engine is None:
            self.panel.setEnabled(False)
            self.statusBar().showMessage("Locating download tools…")
        else:
            self._tools_ready()

    def _px(self, size: int) -> int:
        return round(size * self._scale)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "panel"):
            self._fit_workspace()

    def _fit_workspace(self) -> None:
        narrow = self.width() < 960 * self._scale
        short = self.height() < 570 * self._scale
        compact = self.width() < 830 * self._scale
        if self._layout_key == (narrow, short, compact):
            return
        self._layout_key = (narrow, short, compact)
        self.rail.set_compact(narrow)
        self.source.setPlaceholderText("Paste a URL" if compact else "Paste a URL or drop a links file")
        x, y = self._px(15 if narrow else 28), self._px(10 if short else 22)
        self.content.setContentsMargins(x, y, x, y)
        self.workspace.setSpacing(self._px(10 if short else 18))
        pad = self._px(12 if short or narrow else 18)
        self.panel.layout().setContentsMargins(pad, pad, pad, pad)
        self.panel.layout().setSpacing(self._px(9 if short else 15))

    def _header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(self._px(14))
        header.addWidget(label("Downloads", "title"))
        self.input_hint = ElidedLabel()
        header.addWidget(self.input_hint, 1)
        self.open_folder = Button("Open folder", "folder", role="quiet")
        self.open_folder.clicked.connect(self._open_folder)
        header.addWidget(self.open_folder)
        return header

    def _options(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(panel)
        top = QHBoxLayout()
        top.setSpacing(self._px(9))
        self.source = SourceInput()
        self.source.setObjectName("source")
        self.source.setAccessibleName("URL or links file")
        self.source.setClearButtonEnabled(True)
        self.source.addAction(icon("link"), QLineEdit.ActionPosition.LeadingPosition)
        self.paste_button = Button("Paste", "paste")
        self.fetch_button = Button("Fetch", "fetch")
        self.fetch_button.setToolTip("Fetch title, available qualities, and all subtitle languages")
        self.fetch_button.setEnabled(False)
        self.add_button = Button("Add to queue", "plus", role="primary", color="#FFFFFF")
        top.addWidget(self.source, 1)
        for button in (self.paste_button, self.fetch_button, self.add_button):
            button.setIconSize(QSize(17, 17) * self._scale)
            top.addWidget(button)
        layout.addLayout(top)

        fields = QGridLayout()
        fields.setHorizontalSpacing(self._px(12))
        fields.setVerticalSpacing(self._px(6))
        self.mode, self.audio_format = mode_choices("Format")
        self.quality = ComboBox()
        self.quality.setProperty("numeric", True)
        self.quality.setToolTip("Maximum video quality. Fetch a video to see available resolutions.")
        self.subtitles = ComboBox()
        self.subtitles.setAccessibleName("Subtitles")
        self.subtitles.setEnabled(False)
        self.subtitles.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.subtitles.currentTextChanged.connect(self.subtitles.setToolTip)
        self.sponsor = ComboBox()
        self.playlist = QCheckBox("Playlist")
        self.playlist.setToolTip("Download the whole playlist for a single link.")
        for column, (name, field) in enumerate([
            ("Mode", self.mode), ("Quality", self.quality), ("SponsorBlock", self.sponsor),
        ]):
            caption = label(name, "field")
            caption.setBuddy(field)
            if field is self.quality:
                self.quality_label = caption
            field.setAccessibleName(name)
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            fields.addWidget(caption, 0, column)
            fields.addWidget(field, 1, column)
            fields.setColumnStretch(column, (24, 38, 38)[column])
        fields.addWidget(self.audio_format, 1, 1)
        self.audio_format.hide()
        tracks = QHBoxLayout()
        self.subtitle_label = label("Subtitles", "field")
        self.subtitle_label.setBuddy(self.subtitles)
        tracks.addWidget(self.subtitle_label)
        tracks.addWidget(self.subtitles, 1)
        fields.addLayout(tracks, 2, 0, 1, 3)
        layout.addLayout(fields)

        folder = QHBoxLayout()
        folder.setSpacing(self._px(10))
        self.folder = QLineEdit()
        self.folder.setAccessibleName("Output folder")
        self.folder.setPlaceholderText("Output folder")
        self.folder.setToolTip("Folder changes apply to this session.")
        self.folder.addAction(icon("folder"), QLineEdit.ActionPosition.LeadingPosition)
        self.browse_button = Button("Browse…", role="action")
        self.browse_button.setToolTip("Change the output folder for this session.")
        folder.addWidget(self.folder, 1)
        folder.addWidget(self.browse_button)
        folder.addSpacing(self._px(8))
        folder.addWidget(self.playlist)
        layout.addLayout(folder)
        self.message = ElidedLabel(role="error")
        self.message.hide()
        layout.addWidget(self.message)

        self.paste_button.clicked.connect(self._paste)
        self.source.feedback.connect(self.input_hint.setText)
        self.source.failed.connect(self._notice)
        self.source.submitted.connect(self._submit)
        self.source.textChanged.connect(self._source_changed)
        self.source.returnPressed.connect(self._enqueue)
        self.fetch_button.clicked.connect(self._fetch)
        self.add_button.clicked.connect(self._enqueue)
        self.mode.currentIndexChanged.connect(self._change_mode)
        self.playlist.toggled.connect(self._reset_inspection)
        self.folder.editingFinished.connect(self._commit_folder)
        self.browse_button.clicked.connect(self._browse)
        return panel

    @Slot()
    def _tools_ready(self) -> None:
        self.panel.setEnabled(True)
        self._apply_defaults()
        if self.controller.startup_warnings:
            self._notice(self.controller.startup_warnings[0])
        elif not self.controller.tools.yt_dlp:
            self._notice("yt-dlp is missing. Add it to bin or PATH and restart Downlow.")
        if self.pages.currentWidget() is self.downloads_page:
            self.source.setFocus()
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        bar.setMinimumHeight(self._px(38))
        bar.setContentsMargins(self._px(14), 0, self._px(16), 0)
        bar.showMessage("Ready")
        tools = self.controller.tools
        for name, path in (
            ("yt-dlp", tools.yt_dlp), ("FFmpeg", tools.ffmpeg),
            ("ffprobe", tools.ffprobe), ("Deno", tools.deno),
        ):
            pill = QFrame()
            pill.setObjectName("tool")
            pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            status = f"{name} — {path or 'Missing'}"
            pill.setToolTip(status)
            pill.setAccessibleName(status)
            row = QHBoxLayout(pill)
            row.setContentsMargins(self._px(8), self._px(2), self._px(9), self._px(2))
            row.setSpacing(self._px(4))
            indicator = label("", "indicator")
            indicator.setPixmap(icon("check" if path else "missing", ACCENT if path else AMBER).pixmap(14, 14))
            row.addWidget(indicator)
            row.addWidget(label(name, "toolName"))
            bar.addPermanentWidget(pill)

    @Slot(str)
    def _notice(self, text: str) -> None:
        self.message.setText(" ".join(text.splitlines()))
        self.message.setToolTip(text)
        self.message.setVisible(bool(text))
        self.message.parentWidget().updateGeometry()

    @Slot()
    def _paste(self) -> None:
        text = QGuiApplication.clipboard().text().strip()
        if text:
            self.source.setText(" ".join(text.splitlines()))
        else:
            self._notice("The clipboard contains no text.")
        self.source.setFocus()

    @Slot()
    def _downloads(self) -> None:
        self.pages.setCurrentWidget(self.downloads_page)
        self.source.setFocus()

    @Slot()
    def _settings(self) -> None:
        self.pages.setCurrentWidget(self.settings_page)

    @Slot()
    def _apply_defaults(self) -> None:
        settings = self.controller.settings
        with QSignalBlocker(self.mode):
            restore_mode(self.mode, self.audio_format, settings.default_mode)
        self._change_mode(reset_folder=True)
        if self.controller.tools.ffmpeg:
            preset = self.sponsor.findData(SponsorBlock(settings.default_sponsorblock))
            self.sponsor.setCurrentIndex(max(0, preset))

    @Slot()
    def _change_mode(self, *, reset_folder: bool = False) -> None:
        video = self.mode.currentData() == "video"
        self.quality_label.setText("Quality" if video else "Format")
        self.quality_label.setBuddy(self.quality if video else self.audio_format)
        self.quality.setVisible(video)
        self.subtitle_label.setVisible(video)
        self.subtitles.setVisible(video)
        self.audio_format.setVisible(not video)
        previous = self.sponsor.currentData()
        self.sponsor.clear()
        for preset, label in SPONSORS.items():
            if video or preset is not SponsorBlock.MARK:
                self.sponsor.addItem(label, preset)
        if previous is not None:
            self.sponsor.setCurrentIndex(max(0, self.sponsor.findData(previous)))
        self.sponsor.setEnabled(bool(self.controller.tools.ffmpeg))
        # Follow mode defaults until the user chooses a specific destination.
        current = self.folder.text().strip()
        if reset_folder or not current or current == self._automatic_folder:
            self._automatic_folder = str(self.controller.output_dir(selected_mode(self.mode, self.audio_format)))
            self.folder.setText(self._automatic_folder)
        self._reset_inspection()

    def _commit_folder(self) -> bool:
        path = self.folder.text().strip()
        if not path:
            self._notice("Enter an output folder or choose one with Browse.")
            return False
        try:
            mode = selected_mode(self.mode, self.audio_format)
            self.controller.set_output_dir(mode, Path(path))
            self.folder.setText(str(self.controller.output_dir(mode)))
        except (OSError, RuntimeError, ValueError) as exc:
            self._notice(str(exc))
            return False
        return True

    @Slot()
    def _browse(self) -> None:
        mode = self.mode.currentData()

        def selected(folder: str) -> None:
            if self.mode.currentData() != mode:
                return
            self.folder.setText(folder)
            if self._commit_folder():
                self._notice("")

        choose_path(self.folder, "Choose output folder", selected, scale=self._scale)

    @Slot()
    def _open_folder(self) -> None:
        if self._commit_folder():
            self._open_path(self.controller.output_dir(selected_mode(self.mode, self.audio_format)))

    def _open_path(self, path: Path) -> None:
        # Delegate to the desktop without probing a potentially slow mounted drive.
        try:
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.absolute()))):
                return
        except (OSError, RuntimeError, ValueError) as exc:
            self._notice(f"Could not open {path}: {exc}")
            return
        self._notice(f"Could not open {path}. Missing folders are created when a download starts.")

    @Slot(str, bool)
    def _open_result(self, job_id: str, open_file: bool) -> None:
        job = self.controller.jobs.get(job_id)
        if not job or not isinstance(job.request, DownloadRequest) or job.result is None:
            return
        files = job.result.output_files
        path = job.request.destination
        if files:
            path = files[0] if open_file else files[0].parent
        self._open_path(path)

    @Slot(str)
    def _details(self, job_id: str) -> None:
        job = self.controller.jobs.get(job_id)
        if job is None:
            return
        dialog = DetailsDialog(job, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    @Slot()
    def _clear_finished(self) -> None:
        if any(job.error and job.error.message == self.message.text() for job in self.controller.jobs.values()):
            self._notice("")
        self.controller.clear_finished()

    @Slot()
    def _source_changed(self) -> None:
        # Pasting a URL must not discard options selected before entering it.
        if self._inspecting or self._snapshot or not self.source.text():
            self._reset_inspection()
        else:
            self.fetch_button.setEnabled(bool(self._fetch_url()))
            self._notice("")

    def _fetch_url(self) -> str | None:
        if self.mode.currentData() != "video" or self.playlist.isChecked():
            return None
        return self.source.video_url()

    @Slot()
    def _reset_inspection(self) -> None:
        self.source.cancel_submission()
        if self._inspecting or self._snapshot:
            self.input_hint.clear()
        if self._inspecting:
            previous, self._inspecting = self._inspecting, None
            self.controller.cancel(previous)
        self._snapshot = None
        self._notice("")
        video = self.mode.currentData() == "video"
        settings = self.controller.settings
        self.quality.clear()
        self.quality.addItem("Best", None)
        for height in QUALITIES:
            self.quality.addItem(f"{height}p", height)
        if video:
            self._select_quality(settings.default_quality)
        self.subtitles.clear()
        self.subtitles.addItem(f"Default: {SUBTITLE_LABELS[settings.default_subtitles]}")
        self._enable_options()

    def _enable_options(self) -> None:
        video = self.mode.currentData() == "video"
        self.quality.setEnabled(video)
        self.subtitles.setEnabled(video and self._snapshot is not None)
        self.fetch_button.setIcon(icon("fetch"))
        self.fetch_button.setText("Fetch")
        self.fetch_button.setEnabled(bool(self._fetch_url()))
        self.add_button.setEnabled(True)

    def _select_quality(self, height: int | None) -> None:
        if height is not None:
            if self.quality.findData(height) < 0:
                self.quality.addItem(f"{height}p", height)
            self.quality.setCurrentIndex(self.quality.findData(height))

    @Slot()
    def _fetch(self) -> None:
        if self._inspecting:
            self.controller.cancel(self._inspecting)
            return
        url = self._fetch_url()
        if not url or self._closing:
            return
        self._reset_inspection()
        self.fetch_button.setIcon(icon("stop"))
        self.fetch_button.setText("Cancel")
        self.quality.setEnabled(False)
        self.add_button.setEnabled(False)
        self.input_hint.setText("Fetch queued" if self.controller.busy else "Fetching…")
        self._inspecting = self.controller.inspect(url)

    @Slot(InspectionResult)
    def _inspected(self, result: InspectionResult) -> None:
        if result.job_id != self._inspecting:
            return
        self._snapshot = result
        self.quality.clear()
        self.quality.addItem("Best", None)
        for option in result.metadata.resolutions:
            label = f"{option.height}p"
            if option.label and label != option.label:
                label += f" ({option.label})"
            self.quality.addItem(label, option.height)
        settings = self.controller.settings
        self._select_quality(result.metadata.resolve_height(settings.default_quality))
        preferred = result.metadata.preferred_subtitle(settings.default_subtitles)
        self.subtitles.clear()
        self.subtitles.addItem("Off")
        for index, track in enumerate(result.metadata.subtitle_tracks, start=1):
            self.subtitles.addItem(_track_label(track), track)
            if track == preferred:
                self.subtitles.setCurrentIndex(index)
        self.input_hint.setText(result.metadata.title or "Video fetched")

    @Slot()
    def _enqueue(self) -> None:
        if not self._inspecting:
            self.source.submit()

    @Slot(tuple)
    def _submit(self, targets: tuple[str, ...]) -> None:
        if self._closing or self._inspecting:
            return
        if self.playlist.isChecked() and len(targets) != 1:
            self._notice("Use one link for a playlist, or turn off Playlist for a batch.")
            return
        if not self._commit_folder():
            return
        mode = selected_mode(self.mode, self.audio_format)
        settings = self.controller.settings
        cookies = settings.cookies
        title = ""
        preset = settings.default_subtitles if mode is DownloadMode.VIDEO else "off"
        tracks = ()
        if self._snapshot:
            if targets != (self._snapshot.url,):
                self._reset_inspection()
                self._notice("The link changed. Fetch the new video before using its options.")
                return
            cookies = self._snapshot.cookies
            title = self._snapshot.metadata.title
            preset = "off"
            if track := self.subtitles.currentData():
                tracks = (track,)
        request = DownloadRequest(
            targets, self.controller.output_dir(mode), mode,
            playlist=self.playlist.isChecked(),
            quality=self.quality.currentData() if mode is DownloadMode.VIDEO else None,
            subtitles=tracks, subtitle_preset=preset,
            sponsorblock=self.sponsor.currentData(), cookies=cookies,
            rate_limit=settings.rate_limit, container=settings.container,
        )
        self.controller.enqueue(request, title=title)
        self.source.clear()
        self.source.setFocus()

    @Slot(Job)
    def _job_changed(self, job: Job) -> None:
        if job.state is JobState.CANCELLING and self._cookie_dialog:
            self._cookie_dialog.reject()
        if isinstance(job.request, InspectionRequest):
            if job.job_id == self._inspecting:
                self._inspection_changed(job)
            return
        card = self.activity.cards.get(job.job_id)
        same_stage = card is not None and card.state == job.state
        self.activity.refresh(job)
        if same_stage and not job.error:
            return
        if job.error:
            self._notice(job.error.message)
        elif job.state is JobState.QUEUED:
            self._notice("")
        pending = sum(j.state is JobState.QUEUED and isinstance(j.request, DownloadRequest)
                      for j in self.controller.jobs.values())
        self.activity.summary.setText(f"{pending} waiting" if pending else "")
        if job.state is not JobState.QUEUED:
            self.statusBar().showMessage(job.state.value)

    def _inspection_changed(self, job: Job) -> None:
        if job.result is None:
            self.input_hint.setText(job.state.value + "…")
            self.statusBar().showMessage(job.state.value)
            self.fetch_button.setEnabled(job.cancellable)
            return
        self._inspecting = None
        if job.state is JobState.COMPLETED and self._snapshot:
            self._enable_options()
        else:
            self._reset_inspection()
            self.input_hint.setText("Fetch " + job.state.value.lower())
        if job.error:
            self._notice(job.error.message)

    @Slot(CookiePrompt)
    def _ask_cookies(self, prompt: CookiePrompt) -> None:
        if self._closing:
            prompt.answer(None)
            return
        dialog = CookieDialog(prompt.error, self)
        self._cookie_dialog = dialog

        def answer(code: int) -> None:
            browser = dialog.browser.currentText() if code == QDialog.DialogCode.Accepted else None
            prompt.answer(browser, bool(browser) and dialog.remember.isChecked())
            self._cookie_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(answer)
        dialog.show()

    @Slot()
    def _idle(self) -> None:
        self.statusBar().showMessage("Ready")
        if self._closing:
            self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True
        self.source.invalidate()
        if self.controller.busy:
            event.ignore()
            self.setEnabled(False)
            self.controller.cancel_all()
            self.statusBar().showMessage("Stopping downloads…")
        else:
            self.controller.cancel_all()
            super().closeEvent(event)
