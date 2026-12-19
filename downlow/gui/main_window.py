"""Desktop adapter for the shared download engine."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QUrl, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QLineEdit, QMainWindow, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from downlow import DownloadMode, DownloadRequest, SponsorBlock, SubtitleTrack
from downlow.commands import ENGLISH_SUBTITLES

from .activity import Activity
from .controller import Job, JobState, QueueController
from .dialogs import CookieDialog, DetailsDialog, SubtitleDialog, choose_path
from .navigation import Rail
from .settings_page import QUALITIES, SPONSORS, SettingsPage, mode_choices, restore_mode, selected_mode
from .source import SourceInput
from .style import ACCENT, AMBER, Button, ComboBox, ElidedLabel, apply_theme, icon, label
from .worker import CookiePrompt, InspectionRequest, InspectionResult


class MainWindow(QMainWindow):
    def __init__(self, controller: QueueController | None = None):
        super().__init__()
        self.controller = controller or QueueController(parent=self)
        self._inspecting: str | None = None
        self._snapshot: InspectionResult | None = None
        self._subtitles: tuple[SubtitleTrack, ...] = ()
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
        self.inspect_button = Button("Inspect", "inspect")
        self.add_button = Button("Add to queue", "plus", role="primary", color="#FFFFFF")
        top.addWidget(self.source, 1)
        for button in (self.paste_button, self.inspect_button, self.add_button):
            button.setIconSize(QSize(17, 17) * self._scale)
            top.addWidget(button)
        layout.addLayout(top)

        fields = QGridLayout()
        fields.setHorizontalSpacing(self._px(12))
        fields.setVerticalSpacing(self._px(6))
        self.mode, self.audio_format = mode_choices("Format")
        self.quality = ComboBox()
        self.quality.setProperty("numeric", True)
        self.quality.setToolTip("Maximum video quality. Inspect a video to see available resolutions.")
        self.subtitles = ComboBox()
        self.subtitles.setToolTip("Choose English or inspect a video to see all its tracks.")
        self.sponsor = ComboBox()
        self.playlist = QCheckBox("Playlist")
        self.playlist.setToolTip("Download the whole playlist for a single link.")
        for column, (name, field) in enumerate([
            ("Mode", self.mode), ("Quality", self.quality),
            ("Subtitles", self.subtitles), ("SponsorBlock", self.sponsor),
        ]):
            caption = label(name, "field")
            caption.setBuddy(field)
            if field is self.quality:
                self.quality_label = caption
            elif field is self.subtitles:
                self.subtitle_label = caption
            field.setAccessibleName(name)
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            fields.addWidget(caption, 0, column)
            fields.addWidget(field, 1, column)
            fields.setColumnStretch(column, (30, 19, 20, 31)[column])
        fields.addWidget(self.audio_format, 1, 1, 1, 2)
        self.audio_format.hide()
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
        self.inspect_button.clicked.connect(self._inspect)
        self.add_button.clicked.connect(self._enqueue)
        self.mode.currentIndexChanged.connect(self._change_mode)
        self.playlist.toggled.connect(self._reset_inspection)
        self.subtitles.activated.connect(self._pick_subtitles)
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
            self._notice("")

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
        self._subtitle_options(use_english=video and settings.default_subtitles == "en")
        self.quality.setEnabled(video)
        self.subtitles.setEnabled(video)
        self.inspect_button.setIcon(icon("inspect"))
        self.inspect_button.setText("Inspect")
        self.inspect_button.setEnabled(video and not self.playlist.isChecked())
        self.add_button.setEnabled(True)

    def _select_quality(self, height: int | None) -> None:
        if height is not None:
            if self.quality.findData(height) < 0:
                self.quality.addItem(f"{height}p", height)
            self.quality.setCurrentIndex(self.quality.findData(height))

    @Slot()
    def _inspect(self) -> None:
        if self._inspecting:
            self.controller.cancel(self._inspecting)
            return
        self.source.submit(inspect=True)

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
        self._subtitle_options(use_english=settings.default_subtitles == "en")
        self.input_hint.setText(result.metadata.title or "Video inspected")

    def _subtitle_options(self, *, use_english: bool | None = None) -> None:
        tracks = self._snapshot.metadata.subtitles if self._snapshot else None
        english = ENGLISH_SUBTITLES if tracks is None else tuple(t for t in tracks if t.code in ("en", "en-orig"))
        if use_english is not None:
            self._subtitles = english if use_english else ()
        self.subtitles.clear()
        self.subtitles.addItem("Unavailable" if tracks == () else "Off", ())
        if english:
            self.subtitles.addItem("English", english)
        if self._subtitles:
            if self._subtitles != english:
                name = self._subtitles[0].code if len(self._subtitles) == 1 else f"{len(self._subtitles)} tracks"
                self.subtitles.addItem(name, self._subtitles)
            self.subtitles.setCurrentIndex(self.subtitles.count() - 1)
        if tracks:
            self.subtitles.addItem("Choose tracks…")

    @Slot(int)
    def _pick_subtitles(self, index: int) -> None:
        tracks = self.subtitles.itemData(index)
        if tracks is not None:
            self._subtitles = tuple(tracks)
            return
        if self._snapshot is None:
            return
        self._subtitle_options()
        snapshot = self._snapshot
        dialog = SubtitleDialog(snapshot.metadata.subtitles, self._subtitles, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def selected() -> None:
            if self._snapshot is snapshot:
                self._subtitles = dialog.selection()
                self._subtitle_options()

        dialog.accepted.connect(selected)
        dialog.open()

    @Slot()
    def _enqueue(self) -> None:
        if not self._inspecting:
            self.source.submit(inspect=False)

    @Slot(tuple, bool)
    def _submit(self, targets: tuple[str, ...], inspect: bool) -> None:
        if self._closing or self._inspecting:
            return
        if inspect:
            if len(targets) != 1:
                self._notice("Inspect one video at a time. You can add multiple links directly to the queue.")
                return
            self._reset_inspection()
            self.inspect_button.setIcon(icon("stop"))
            self.inspect_button.setText("Cancel")
            self.quality.setEnabled(False)
            self.subtitles.setEnabled(False)
            self.add_button.setEnabled(False)
            self.input_hint.setText("Inspection queued" if self.controller.busy else "Inspecting…")
            self._inspecting = self.controller.inspect(targets[0])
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
        if self._snapshot:
            if targets != (self._snapshot.url,):
                self._reset_inspection()
                self._notice("The links file changed. Inspect the new target before using its options.")
                return
            cookies = self._snapshot.cookies
            title = self._snapshot.metadata.title
        request = DownloadRequest(
            targets, self.controller.output_dir(mode), mode,
            playlist=self.playlist.isChecked(),
            quality=self.quality.currentData() if mode is DownloadMode.VIDEO else None,
            subtitles=self._subtitles if mode is DownloadMode.VIDEO else (),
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
            self.inspect_button.setEnabled(job.cancellable)
            return
        self._inspecting = None
        self.inspect_button.setIcon(icon("inspect"))
        self.inspect_button.setText("Inspect")
        self.inspect_button.setEnabled(True)
        self.quality.setEnabled(True)
        self.subtitles.setEnabled(self._snapshot is None or bool(self._snapshot.metadata.subtitles))
        self.add_button.setEnabled(True)
        if job.state is not JobState.COMPLETED:
            self.input_hint.setText("Inspection " + job.state.value.lower())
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
