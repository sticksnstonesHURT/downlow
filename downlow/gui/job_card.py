"""One download, painted in logical pixels from a structured job snapshot."""
from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsOpacityEffect, QHBoxLayout, QVBoxLayout, QWidget

from downlow import DownloadMode, DownloadRequest

from .controller import Job, JobState
from .style import ACCENT, AMBER, BORDER, DANGER, MUTED, SURFACE, Button, ElidedLabel, icon, label

MODES = {
    DownloadMode.VIDEO: "Video",
    DownloadMode.AUDIO_MP3: "Audio MP3",
    DownloadMode.AUDIO_ORIGINAL: "Audio Original",
    DownloadMode.AUDIO_BOTH: "Audio Both",
}

# Text, badge background, card outline.
_COLORS = {
    JobState.DOWNLOADING: ("#6CE687", "#143B24", "#346546"),
    JobState.POSTPROCESSING: ("#81E69A", "#163825", "#356548"),
    JobState.COMPLETED: ("#66DB7C", "#183723", "#29643A"),
    JobState.FAILED: (DANGER, "#401F28", "#A33A4C"),
    JobState.PARTIAL: (AMBER, "#3A301D", "#865F22"),
    JobState.CANCELLED: ("#E2BB79", "#312B21", "#4C4334"),
}


def _size(value: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"
        value /= 1024


def _eta(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:" if hours else "") + f"{minutes:02}:{seconds:02}"


class JobCard(QWidget):
    cancel_requested = Signal(str)
    retry_requested = Signal(str)
    details_requested = Signal(str)
    open_requested = Signal(str, bool)

    def __init__(self, job: Job):
        super().__init__()
        request = job.request
        assert isinstance(request, DownloadRequest)
        self.job_id = job.job_id
        self.state = None
        self.fill = 0.0
        self._target = 0.0
        self._border = BORDER
        self._new = True
        self.progress_animation = QVariantAnimation(self)
        self.progress_animation.setDuration(175)
        self.progress_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.progress_animation.valueChanged.connect(self._set_fill)
        self.shimmer = QVariantAnimation(self)
        self.shimmer.setStartValue(0.0)
        self.shimmer.setEndValue(1.0)
        self.shimmer.setDuration(1400)
        self.shimmer.setLoopCount(-1)
        self.shimmer.valueChanged.connect(self.update)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 12, 15, 12)
        layout.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(10)
        layout.addLayout(row)
        symbol = "video" if request.mode is DownloadMode.VIDEO else "audio"
        self.media = label("", "media")
        self.media.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.media.setFixedSize(40, 40)
        self.media.setPixmap(icon(symbol, "#B6C6D6").pixmap(22, 22))
        row.addWidget(self.media)
        info = QVBoxLayout()
        info.setSpacing(5)
        row.addLayout(info, 1)
        fallback = "Video download" if symbol == "video" else "Audio download"
        if len(request.targets) > 1:
            fallback = f"Batch of {len(request.targets)} links"
        elif request.playlist:
            fallback = "Playlist"
        title = " ".join(job.title.splitlines()) or fallback
        self.title = ElidedLabel(title, "cardTitle")
        self.title.setToolTip(title)
        self.setAccessibleName(title)
        info.addWidget(self.title)
        subline = QHBoxLayout()
        subline.setSpacing(8)
        info.addLayout(subline)
        mode = MODES[request.mode]
        if request.mode is DownloadMode.VIDEO:
            mode += f" · {request.quality}p" if request.quality else " · Best"
        self.mode = label(mode, "badge")
        self.url = ElidedLabel(request.targets[0])
        self.url.setToolTip(request.targets[0])
        self.index = label("", "badge")
        subline.addWidget(self.mode)
        subline.addWidget(self.index)
        subline.addWidget(self.url, 1)

        self.stage = label("", "state")
        row.addWidget(self.stage, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.cancel = Button("Cancel", role="cancel")
        self.retry = Button("Retry", "retry", role="action")
        self.details = Button("Details", role="action")
        self.open_file = Button("", "arrow", role="action")
        self.open_file.setAccessibleName("Open file")
        self.open_file.setToolTip("Open file")
        self.folder = Button("Open folder", "folder", role="action")
        self.cancel.clicked.connect(lambda: self.cancel_requested.emit(self.job_id))
        self.retry.clicked.connect(lambda: self.retry_requested.emit(self.job_id))
        self.details.clicked.connect(lambda: self.details_requested.emit(self.job_id))
        self.open_file.clicked.connect(lambda: self.open_requested.emit(self.job_id, True))
        self.folder.clicked.connect(lambda: self.open_requested.emit(self.job_id, False))
        for button in (self.cancel, self.retry, self.details, self.open_file, self.folder):
            row.addWidget(button)

        self.stats = QWidget()
        metrics = QHBoxLayout(self.stats)
        metrics.setContentsMargins(0, 0, 0, 0)
        metrics.setSpacing(14)
        self.percent = label("", "percent")
        self.percent.setAccessibleName("Transfer progress")
        self.size_text = ElidedLabel("", "size")
        self.speed = label("", "metric")
        self.eta = label("", "metric")
        metrics.addWidget(self.percent)
        metrics.addWidget(self.size_text, 1)
        metrics.addWidget(self.speed)
        metrics.addWidget(self.eta)
        layout.addWidget(self.stats)
        self.message = ElidedLabel()
        self._last_message = None
        layout.addWidget(self.message)
        self.refresh(job)

    def refresh(self, job: Job) -> None:
        if job.state is not self.state:
            self._set_stage(job)
        message = job.error.message if job.error else job.warning
        if self._last_message != (message, bool(job.error)):
            self._last_message = (message, bool(job.error))
            self.message.setVisible(bool(message))
            if message:
                self.message.setStyleSheet(f"color: {DANGER if job.error else AMBER}")
            self.message.setText(" ".join(message.splitlines()))
            self.message.setToolTip(message)
        progress = job.progress
        self.index.setVisible(bool(progress and progress.playlist_index))
        if progress and progress.playlist_index:
            self.index.setText(f"{progress.playlist_index}/{progress.playlist_count or '?'}")
        if self.state is not JobState.DOWNLOADING or not progress:
            return
        done, total = progress.downloaded_bytes, progress.total_bytes
        estimate = "~" if progress.estimated and not progress.finished else ""
        fraction = 0.0
        percent = "—"
        if progress.finished:
            fraction = 1.0
            percent = "100%"
        elif total and done is not None:
            fraction = min(1.0, max(0.0, done / total))
            percent = f"{estimate}{min(100, max(0, 100 * done // total))}%"
        self.percent.setText(percent)
        size = _size(done) if done is not None else "—"
        if total:
            size += f" / {estimate}{_size(total)}"
        self.size_text.setText(size)
        self.speed.setText(_size(progress.speed_bps) + "/s" if progress.speed_bps is not None else "—")
        eta = _eta(progress.eta_seconds) if progress.eta_seconds is not None else "—"
        self.eta.setText(f"ETA {eta}")
        self.stats.show()
        self._animate_to(fraction)

    def _set_stage(self, job: Job) -> None:
        self.state = job.state
        color, background, self._border = _COLORS.get(self.state, (MUTED, "#262E38", BORDER))
        self.stage.setText(job.state.value)
        self.stage.setStyleSheet(f"color: {color}; background: {background};")
        failed = self.state in (JobState.FAILED, JobState.PARTIAL)
        complete = self.state is JobState.COMPLETED
        self.cancel.setVisible(job.result is None)
        self.cancel.setEnabled(job.cancellable)
        self.retry.setVisible(failed or self.state is JobState.CANCELLED)
        self.details.setVisible(failed)
        self.folder.setVisible(complete)
        self.open_file.setVisible(complete and job.result is not None and len(job.result.output_files) == 1)
        self.stats.hide()
        self.progress_animation.stop()
        self._target = self.fill = 1.0 if complete else 0.0
        self.shimmer.stop()
        if self.state is JobState.POSTPROCESSING and self.isVisible():
            self.shimmer.start()
        self.update()

    def _animate_to(self, fraction: float) -> None:
        if fraction == self._target:
            return
        self.progress_animation.stop()
        self._target = fraction
        if not self.isVisible():
            self.fill = fraction
            return
        self.progress_animation.setStartValue(self.fill)
        self.progress_animation.setEndValue(fraction)
        self.progress_animation.start()

    def _set_fill(self, value: float) -> None:
        self.fill = value
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._new:
            self._new = False
            self.percent.setMinimumWidth(self.percent.fontMetrics().horizontalAdvance("~100%"))
            effect = QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(effect)
            self.appearance = QPropertyAnimation(effect, b"opacity", self)
            self.appearance.setDuration(190)
            self.appearance.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.appearance.setStartValue(0.0)
            self.appearance.setEndValue(1.0)
            self.appearance.finished.connect(lambda: effect.setEnabled(False))
            self.appearance.start()
        if self.state is JobState.POSTPROCESSING:
            self.shimmer.start()

    def hideEvent(self, event) -> None:
        self.shimmer.stop()
        self.progress_animation.stop()
        self.fill = self._target
        if not self._new:
            self.appearance.stop()
            self.graphicsEffect().setEnabled(False)
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            path = QPainterPath()
            path.addRoundedRect(rect, 11, 11)
            painter.fillPath(path, QColor(SURFACE))
            painter.save()
            painter.setClipPath(path)
            if self.state is JobState.DOWNLOADING and self.fill > 0:
                edge = self.width() * self.fill
                painter.fillRect(QRectF(0, 0, edge, self.height()), QColor(46, 160, 67, 46))
                painter.fillRect(QRectF(edge - 1.5, 0, 1.5, self.height()), QColor(63, 185, 80, 180))
            elif self.state is JobState.POSTPROCESSING:
                width = self.width()
                x = (self.shimmer.currentValue() * 1.6 - 0.3) * width
                gradient = QLinearGradient(x - width * .3, 0, x + width * .3, 0)
                gradient.setColorAt(0, QColor(46, 160, 67, 0))
                gradient.setColorAt(.5, QColor(46, 160, 67, 50))
                gradient.setColorAt(1, QColor(46, 160, 67, 0))
                painter.fillRect(rect, gradient)
                gradient.setColorAt(.5, QColor(ACCENT))
                painter.fillRect(QRectF(0, self.height() - 4, width, 3), gradient)
            elif self.state is JobState.COMPLETED:
                painter.fillRect(rect, QColor(46, 160, 67, 14))
            painter.restore()
            painter.setPen(QPen(QColor(self._border), 1.0))
            painter.drawPath(path)
