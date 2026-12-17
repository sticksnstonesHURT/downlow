"""Desktop adapter for the shared download engine."""
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from downlow import DownloadMode, DownloadRequest, SponsorBlock, SubtitleTrack, parse_targets

from .activity import MODES, Activity
from .controller import Job, JobState, QueueController
from .dialogs import CookieDialog, SubtitleDialog
from .style import ACCENT, AMBER, ComboBox, ElidedLabel, apply_theme, icon
from .worker import CookiePrompt, InspectionResult


class MainWindow(QMainWindow):
    def __init__(self, controller: QueueController | None = None):
        super().__init__()
        self.controller = controller or QueueController(parent=self)
        self._inspecting: str | None = None
        self._snapshot: InspectionResult | None = None
        self._subtitles: tuple[SubtitleTrack, ...] = ()
        self._cookie_dialog: CookieDialog | None = None
        self._closing = False
        self.setWindowTitle("Downlow")
        self.setWindowIcon(icon("download", ACCENT))
        self.setMinimumSize(800, 500)
        # Qt reports logical pixels, including on monitors with fractional scaling.
        screen = QGuiApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            initial = QSize(round(available.width() * 0.60), round(available.height() * 0.72))
            self.resize(initial.boundedTo(QSize(1320, 900)).expandedTo(self.minimumSize()))
        apply_theme(self)

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 16, 24, 12)
        layout.setSpacing(12)
        layout.addLayout(self._header())
        layout.addWidget(self._options())
        self.activity = Activity()
        layout.addWidget(self.activity, 1)
        self._status_bar()

        self.activity.cancel_requested.connect(self.controller.cancel)
        self.controller.job_changed.connect(self._job_changed)
        self.controller.inspection_ready.connect(self._inspected)
        self.controller.cookie_requested.connect(self._ask_cookies)
        self.controller.notice.connect(self._notice)
        self.controller.idle.connect(self._idle)
        for job in self.controller.jobs.values():
            self._job_changed(job)
        self._change_mode()
        if self.controller.startup_warnings:
            self._notice(self.controller.startup_warnings[0])
        elif not self.controller.tools.yt_dlp:
            self._notice("yt-dlp is missing. Add it to bin or PATH and restart Downlow.")
        self.source.setFocus()

    def _header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(11)
        logo = QLabel()
        logo.setObjectName("logo")
        logo.setFixedSize(35, 35)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setPixmap(icon("download", "#0c2923").pixmap(23, 23))
        header.addWidget(logo)
        title = QLabel("Downlow")
        title.setObjectName("brand")
        header.addWidget(title)
        header.addStretch()
        self.open_folder = QPushButton(icon("folder"), "Open folder")
        self.open_folder.setObjectName("quiet")
        self.open_folder.clicked.connect(self._open_folder)
        header.addWidget(self.open_folder)
        return header

    def _options(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(15)
        top = QHBoxLayout()
        top.setSpacing(9)
        self.source = QLineEdit()
        self.source.setObjectName("source")
        self.source.setAccessibleName("URL or links file")
        self.source.setPlaceholderText("Paste a video URL, playlist, multiple links or a file path")
        self.source.setClearButtonEnabled(True)
        self.source.addAction(icon("link"), QLineEdit.ActionPosition.LeadingPosition)
        self.paste_button = QPushButton(icon("paste"), "Paste")
        self.inspect_button = QPushButton(icon("inspect"), "Inspect")
        self.add_button = QPushButton(icon("plus", "#0c2923"), "Add to queue")
        self.add_button.setObjectName("primary")
        top.addWidget(self.source, 1)
        for button in (self.paste_button, self.inspect_button, self.add_button):
            button.setIconSize(QSize(17, 17))
            top.addWidget(button)
        layout.addLayout(top)

        fields = QGridLayout()
        fields.setHorizontalSpacing(13)
        fields.setVerticalSpacing(6)
        self.mode = ComboBox()
        for value, label in MODES.items():
            self.mode.addItem(label, value)
        self.quality = ComboBox()
        self.quality.setToolTip("Inspect a single video to see available resolutions.")
        self.subtitle_button = QPushButton("Off")
        self.subtitle_button.setToolTip("Choose English or inspect a video to see all its tracks.")
        self.subtitle_button.setObjectName("subtitle")
        self.sponsor = ComboBox()
        self.playlist = QCheckBox("Playlist")
        self.playlist.setToolTip("Download the whole playlist for a single link.")
        for column, (name, field) in enumerate([
            ("Mode", self.mode), ("Quality", self.quality),
            ("Subtitles", self.subtitle_button), ("SponsorBlock", self.sponsor),
        ]):
            label = QLabel(name)
            label.setObjectName("field")
            label.setBuddy(field)
            field.setAccessibleName(name)
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            fields.addWidget(label, 0, column)
            fields.addWidget(field, 1, column)
            fields.setColumnStretch(column, (12, 11, 9, 12)[column])
        fields.addWidget(self.playlist, 1, 4)
        layout.addLayout(fields)

        folder = QHBoxLayout()
        folder.setSpacing(10)
        self.folder = QLineEdit()
        self.folder.setAccessibleName("Output folder")
        self.folder.setReadOnly(True)
        self.folder.addAction(icon("folder"), QLineEdit.ActionPosition.LeadingPosition)
        self.browse_button = QPushButton("Browse…")
        self.browse_button.setToolTip("Change the output folder for this session.")
        folder.addWidget(self.folder, 1)
        folder.addWidget(self.browse_button)
        layout.addLayout(folder)
        self.message = ElidedLabel()
        self.message.setObjectName("error")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.message.hide()
        layout.addWidget(self.message)

        self.paste_button.clicked.connect(self._paste)
        self.source.textChanged.connect(self._reset_inspection)
        self.source.returnPressed.connect(self._enqueue)
        self.inspect_button.clicked.connect(self._inspect)
        self.add_button.clicked.connect(self._enqueue)
        self.mode.currentIndexChanged.connect(self._change_mode)
        self.playlist.toggled.connect(self._reset_inspection)
        self.subtitle_button.clicked.connect(self._pick_subtitles)
        self.browse_button.clicked.connect(self._browse)
        return panel

    def _status_bar(self) -> None:
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        bar.setMinimumHeight(34)
        bar.setContentsMargins(14, 0, 16, 0)
        bar.showMessage("Ready")
        tools = self.controller.tools
        for name, path in (
            ("yt-dlp", tools.yt_dlp), ("FFmpeg", tools.ffmpeg),
            ("ffprobe", tools.ffprobe), ("Deno", tools.deno),
        ):
            indicator = QLabel()
            indicator.setPixmap(icon("check" if path else "missing", ACCENT if path else AMBER).pixmap(16, 16))
            label = QLabel(name + "  ")
            label.setObjectName("tool")
            status = f"{name} — {path or 'Missing'}"
            label.setAccessibleName(status)
            for item in (indicator, label):
                item.setToolTip(status)
                bar.addPermanentWidget(item)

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
    def _change_mode(self) -> None:
        video = self.mode.currentData() is DownloadMode.VIDEO
        previous = self.sponsor.currentData()
        self.sponsor.clear()
        self.sponsor.addItem("Off", SponsorBlock.NONE)
        if video:
            self.sponsor.addItem("Mark sponsors", SponsorBlock.MARK)
        self.sponsor.addItem("Skip sponsors", SponsorBlock.SKIP)
        self.sponsor.addItem("Deep clean", SponsorBlock.DEEP)
        if previous is not None:
            self.sponsor.setCurrentIndex(max(0, self.sponsor.findData(previous)))
        self.sponsor.setEnabled(bool(self.controller.tools.ffmpeg))
        self._show_folder()
        self._reset_inspection()

    def _show_folder(self) -> None:
        path = str(self.controller.output_dir(self.mode.currentData()))
        self.folder.setText(path)
        self.folder.setToolTip(f"{path}\nFolder changes apply to this session.")
        self.folder.setCursorPosition(len(path))

    @Slot()
    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose output folder", self.folder.text())
        if folder:
            self.controller.set_output_dir(self.mode.currentData(), Path(folder))
            self._show_folder()
            self._notice("")

    @Slot()
    def _open_folder(self) -> None:
        path = self.controller.output_dir(self.mode.currentData())
        # Let the desktop handle network drives without first probing the path here.
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.absolute()))):
            self._notice("Could not open the folder. Missing folders are created when a download starts.")

    @Slot()
    def _reset_inspection(self) -> None:
        # An outstanding inspection may still finish after the user edits the URL.
        self._inspecting = None
        self._snapshot = None
        self._subtitles = ()
        self._notice("")
        self.quality.clear()
        self.quality.addItem("Best", None)
        for height in (2160, 1440, 1080, 720, 480):
            self.quality.addItem(f"Up to {height}p", height)
        self.subtitle_button.setText("Off")
        video = self.mode.currentData() is DownloadMode.VIDEO
        self.quality.setEnabled(video)
        self.subtitle_button.setEnabled(video)
        self.inspect_button.setEnabled(video and not self.playlist.isChecked())
        self.add_button.setEnabled(True)

    def _targets(self) -> tuple[str, ...]:
        try:
            targets, _ = parse_targets(self.source.text())
        except (OSError, ValueError, RuntimeError) as exc:
            self._notice(f"Could not read the links file. {exc}")
            return ()
        if not targets:
            self._notice("Enter a valid HTTP or HTTPS URL, or choose a file containing links.")
            self.source.setFocus()
        return targets

    @Slot()
    def _inspect(self) -> None:
        targets = self._targets()
        if not targets:
            return
        if len(targets) != 1:
            self._notice("Inspect one video at a time. You can add multiple links directly to the queue.")
            return
        self._reset_inspection()
        self.inspect_button.setEnabled(False)
        self.quality.setEnabled(False)
        self.subtitle_button.setEnabled(False)
        self.add_button.setEnabled(False)
        self._inspecting = self.controller.inspect(targets[0])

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
        if not result.metadata.subtitles:
            self.subtitle_button.setText("Unavailable")

    @Slot()
    def _pick_subtitles(self) -> None:
        tracks = self._snapshot.metadata.subtitles if self._snapshot else None
        dialog = SubtitleDialog(tracks, self._subtitles, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._subtitles = dialog.selection()
            text = "Off"
            if self._subtitles:
                if tracks is None:
                    text = "English"
                elif len(self._subtitles) == 1:
                    text = self._subtitles[0].code
                else:
                    text = f"{len(self._subtitles)} tracks"
            self.subtitle_button.setText(text)
        dialog.deleteLater()

    @Slot()
    def _enqueue(self) -> None:
        if self._inspecting:
            return
        targets = self._targets()
        if not targets:
            return
        if self.playlist.isChecked() and len(targets) != 1:
            self._notice("Use one link for a playlist, or turn off Playlist for a batch.")
            return
        mode = self.mode.currentData()
        cookies = self.controller.settings.cookies
        if self._snapshot:
            if targets != (self._snapshot.url,):
                self._reset_inspection()
                self._notice("The links file changed. Inspect the new target before using its options.")
                return
            cookies = self._snapshot.cookies
        request = DownloadRequest(
            targets, self.controller.output_dir(mode), mode,
            playlist=self.playlist.isChecked(), quality=self.quality.currentData(),
            subtitles=self._subtitles, sponsorblock=self.sponsor.currentData(), cookies=cookies,
        )
        self.controller.enqueue(request)
        self.source.clear()
        self.source.setFocus()

    @Slot(Job)
    def _job_changed(self, job: Job) -> None:
        self.activity.refresh(job)
        if job.job_id == self._inspecting and job.result is not None:
            self._inspecting = None
            self.inspect_button.setEnabled(True)
            self.quality.setEnabled(True)
            self.subtitle_button.setEnabled(self._snapshot is None or bool(self._snapshot.metadata.subtitles))
            self.add_button.setEnabled(True)
        if job.state is JobState.CANCELLING and self._cookie_dialog:
            self._cookie_dialog.reject()
        if job.error:
            self._notice(job.error.message)
        pending = sum(j.state is JobState.QUEUED for j in self.controller.jobs.values())
        self.activity.summary.setText(f"{pending} waiting" if pending else "")
        if job.state is not JobState.QUEUED:
            self.statusBar().showMessage(job.state.value)

    @Slot(CookiePrompt)
    def _ask_cookies(self, prompt: CookiePrompt) -> None:
        dialog = CookieDialog(prompt.error, self)
        self._cookie_dialog = dialog

        def answer(code: int) -> None:
            browser = dialog.browser.currentText() if code == QDialog.DialogCode.Accepted else None
            prompt.answer(browser, dialog.remember.isChecked())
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
        if self.controller.busy:
            event.ignore()
            self._closing = True
            self.setEnabled(False)
            self.controller.cancel_all()
            self.statusBar().showMessage("Stopping downloads…")
        else:
            super().closeEvent(event)
