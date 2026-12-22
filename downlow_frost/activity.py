"""Flat activity rows driven by structured worker events."""
import math
import shutil
from collections import Counter
from html import escape
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QRadialGradient
from PySide6.QtWidgets import QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from downlow import DownloadMode, DownloadRequest
from downlow.gui.controller import Job, JobState, QueueController
from downlow.gui.icons import icon
from downlow.gui.job_card import _eta, _size
from downlow.gui.style import ElidedLabel, label

from .progress import TransferMeter
from .theme import DIM, MONO, SECONDARY, TEXT, Appearance, bevel, font, tint
from .widgets import box, button, frame


def format_name(request: DownloadRequest) -> str:
    if request.mode is DownloadMode.VIDEO:
        return f"{request.quality}p" if request.quality else "Best"
    return "MP3" if request.mode is DownloadMode.AUDIO_MP3 else "Original audio"


def _display_state(job: Job) -> JobState:
    # The shared engine marks every failed multi-target command partial, even
    # if it never produced a file. Keep the engine result intact for retries.
    if job.state is JobState.PARTIAL and job.result and not job.result.output_files:
        return JobState.FAILED
    return job.state


def elapsed(since: float) -> str:
    seconds = int(monotonic() - since)
    if seconds < 60:
        return "Just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    return f"{seconds // 3600}h ago"


class DiskSpace(QObject):
    """An unavailable or slow mount must never block editing or navigation."""
    measured = Signal(int, str)
    file_size = Signal(str, str)

    def read(self, generation: int, path: Path) -> None:
        result = "—"
        while True:
            try:
                result = f"{shutil.disk_usage(path).free / 1_000_000_000:.1f} GB FREE"
                break
            except FileNotFoundError:
                if path.parent == path:
                    break
                path = path.parent
            except (OSError, ValueError):
                break
        self.measured.emit(generation, result)

    def measure_output(self, job_id: str, paths: tuple[Path, ...]) -> None:
        try:
            size = sum(path.stat().st_size for path in dict.fromkeys(paths))
        except (OSError, ValueError):
            return
        self.file_size.emit(job_id, _size(size))


class QueueRow(QWidget):
    def __init__(self, queue: "QueueView", job: Job):
        super().__init__()
        self.job = job
        self.meter = TransferMeter(job.request.mode is DownloadMode.VIDEO)
        self.appearance = queue.appearance
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self._stage = None
        self.final_size = ""
        self._since = self._changed = monotonic()
        self._from = self._goal = 0.
        self.layout_row = box(self)
        self.info = QVBoxLayout()
        self.layout_row.addLayout(self.info, 1)
        self.title = ElidedLabel(role="rowTitle")
        self.info.addWidget(self.title)
        self.telemetry = Telemetry()
        self.info.addWidget(self.telemetry)
        self.engine = label("FFmpeg", "tool")
        self.cancel = button("Cancel", "rowAction")
        self.retry = button("Retry", "rowAction")
        self.details = button("Details", "rowAction")
        self.open = button("Open", "rowAction")
        self.folder = button("Folder", "rowAction")
        self.open.setAccessibleName("Open downloaded file")
        self.folder.setAccessibleName("Show downloaded file in folder")
        self.folder.setToolTip("Show file in folder")
        self.cancel.clicked.connect(lambda: queue.controller.cancel(self.job.job_id))
        self.retry.clicked.connect(lambda: queue.retry(self))
        self.details.clicked.connect(lambda: queue.show_details.emit(self.job))
        self.open.clicked.connect(lambda: queue.open_result.emit(self.job, True))
        self.folder.clicked.connect(lambda: queue.open_result.emit(self.job, False))
        for item in (self.engine, self.cancel, self.retry, self.details, self.open, self.folder):
            self.layout_row.addWidget(item)
        self.fit(self.appearance)
        self.refresh()

    def fit(self, appearance: Appearance) -> None:
        self.appearance = appearance
        p = appearance.px
        self.setFixedHeight(p(74))
        self.layout_row.setContentsMargins(p(20), p(12), p(20), p(12))
        self.layout_row.setSpacing(p(8))
        self.info.setSpacing(p(3))
        self.telemetry.setFixedHeight(p(18))
        self.telemetry.face = font(p(11.5), MONO)
        self._metrics()
        self.update()

    def refresh(self) -> None:
        job = self.job
        request = job.request
        title = job.title
        if not title:
            if len(request.targets) > 1:
                title = f"Batch of {len(request.targets)} links"
            elif request.playlist:
                title = f"Playlist · {request.targets[0]}"
            else:
                title = request.targets[0]
        title = " ".join(title.splitlines())
        if title != self.title.text():
            self.title.setText(title)
            self.title.setToolTip("<qt>" + escape(title) + "</qt>")
            self.setAccessibleName(title)
        if self._stage != job.state:
            # The controller clears job.progress at the next download stage.
            # The first byte sample can arrive up to one throttle interval later.
            next_download = (self._stage is JobState.POSTPROCESSING and job.state is JobState.DOWNLOADING
                             and not request.single and job.progress is None)
            self._stage = job.state
            self._since = monotonic()
            if job.state is JobState.QUEUED or next_download:
                self.meter = TransferMeter(request.mode is DownloadMode.VIDEO)
                self._from = self._goal = 0.
                self.final_size = ""
            done = job.state is JobState.COMPLETED
            failed = job.state in (JobState.FAILED, JobState.PARTIAL)
            self.cancel.setVisible(job.result is None)
            self.cancel.setEnabled(job.cancellable)
            self.retry.setVisible(failed or job.state is JobState.CANCELLED)
            self.details.setVisible(failed)
            self.open.setVisible(bool(done and job.result and len(job.result.output_files) == 1))
            self.folder.setVisible(done)
            self.setCursor(Qt.CursorShape.PointingHandCursor if done else Qt.CursorShape.ArrowCursor)
            self.engine.setVisible(job.state is JobState.POSTPROCESSING)
        if job.state in (JobState.DOWNLOADING, JobState.POSTPROCESSING):
            previous = self.meter.index
            self.meter.sample(job.progress, job.state is JobState.POSTPROCESSING)
            next_item = previous is not None and self.meter.index != previous
            target = self.meter.percent / 100
            if target != self._goal or next_item:
                self._from = 0. if next_item else self.fraction()
                self._goal, self._changed = target, monotonic()
        elif job.state is JobState.COMPLETED:
            self.meter.percent = 100.
            self._from = self._goal = 1.
        self._metrics()
        self.update()

    def _metrics(self) -> None:
        job, progress = self.job, self.job.progress
        request = job.request
        fmt = format_name(request)
        size = _size(progress.total_bytes) if progress and progress.total_bytes else ""
        state = _display_state(job)
        percent = f"{self.meter.percent:.0f}%"
        if state is JobState.DOWNLOADING:
            parts = [(percent, TEXT), (self.meter.label, SECONDARY)]
            if progress and progress.speed_bps is not None:
                parts.append((_size(progress.speed_bps) + "/s", self.appearance.colors.accent))
            if progress and progress.eta_seconds is not None:
                parts.append(("ETA " + _eta(progress.eta_seconds), SECONDARY))
            if progress and progress.downloaded_bytes is not None:
                parts.append((_size(progress.downloaded_bytes) + (f" / {size}" if size else ""), SECONDARY))
            parts.append((fmt, SECONDARY))
        elif state is JobState.POSTPROCESSING:
            parts = [(percent, TEXT), (self.meter.label, SECONDARY), (fmt, DIM)]
        elif state is JobState.COMPLETED:
            self._age = elapsed(self._since)
            parts = [(percent, TEXT), ("Completed", SECONDARY), (fmt, DIM), (self.final_size, DIM), (self._age, DIM)]
        elif job.error:
            parts = [(state.value, "#FCA5A5")]
            if state is JobState.PARTIAL and job.result:
                count = len(job.result.output_files)
                parts.append((f"{count} file{'s' if count != 1 else ''} saved", TEXT))
            parts.append((" ".join((job.warning or job.error.message).splitlines()), SECONDARY))
        else:
            parts = [(job.state.value, SECONDARY), (fmt, DIM)]
        if progress and progress.playlist_index:
            parts.insert(0, (f"Item {progress.playlist_index}/{progress.playlist_count or '?'}", TEXT))
        if job.warning and not job.error:
            parts.append((" ".join(job.warning.splitlines()), "#FCD68D"))
        self.telemetry.set_parts(parts)

    def mouseDoubleClickEvent(self, event) -> None:
        if (self.job.state is JobState.COMPLETED and event.button() == Qt.MouseButton.LeftButton
                and not isinstance(self.childAt(event.position().toPoint()), QPushButton)):
            self.folder.click()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def fraction(self) -> float:
        t = min(1., (monotonic() - self._changed) / .42)
        return self._from + (self._goal - self._from) * (1 - (1 - t) ** 3)

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        # Refresh relative time on the next exposure or interaction. A list
        # of completed downloads needs no periodic wakeups.
        if self._stage is JobState.COMPLETED and self._age != elapsed(self._since):
            self._metrics()
        color = self.appearance.colors.accent
        depth = self.window().appearance.frost / 100
        now = monotonic() - self._since
        with QPainter(self) as p:
            if self.underMouse():
                p.fillRect(self.rect(), tint("#FFFFFF", .028))
            if self._stage in (JobState.DOWNLOADING, JobState.POSTPROCESSING):
                p.fillRect(self.rect(), tint("#08090C", .22))
                bevel(p, QRectF(self.rect()), color, depth * .36)
                end = w * self.fraction()
                if end > 0:
                    area = QRectF(0, 0, end, h)
                    wash = QLinearGradient(0, 0, end, 0)
                    for pos, alpha in ((0., .075), (.68, .10 + depth * .06), (1., .16 + depth * .07)):
                        wash.setColorAt(pos, tint(color, alpha))
                    p.fillRect(area, wash)
                    lens = QLinearGradient(0, 0, 0, h)
                    for pos, alpha in ((0., .14), (.24, .026), (.65, 0.), (1., .05)):
                        lens.setColorAt(pos, tint("#FFFAF2", alpha * depth))
                    p.fillRect(area, lens)
                    bevel(p, area, color, depth)
                    span = max(100, end)
                    x = (now / 3.2 % 1 * 2 - 1) * span
                    sheen = QLinearGradient(x, 0, x + span, -span * .25)
                    for pos, alpha in ((0., 0.), (.38, .05), (.51, .10), (.64, .05), (1., 0.)):
                        sheen.setColorAt(pos, tint("#FFF8E9" if pos == .51 else color, alpha * depth))
                    p.fillRect(area, sheen)
                    front = QLinearGradient(end - 15, 0, end, 0)
                    front.setColorAt(0, tint(color, 0))
                    front.setColorAt(1, tint(color, .07 + depth * (.12 + .05 * math.sin(now * 2.7))))
                    p.fillRect(area, front)
                    p.fillRect(QRectF(end - 1, 1, 1, h - 3), tint(color, .34 + .26 * depth))
                    edge = QLinearGradient(0, 0, end, 0)
                    edge.setColorAt(0, tint(color, .42))
                    edge.setColorAt(1, QColor(color))
                    p.fillRect(QRectF(0, h - 2, end, 2), edge)
                    glow = QRadialGradient(end - 4, h - 1, 15)
                    glow.setColorAt(0, QColor(color))
                    glow.setColorAt(1, tint(color, 0))
                    p.fillRect(QRectF(end - 20, h - 17, 32, 17), glow)
            elif self._stage is JobState.COMPLETED:
                p.fillRect(0, h - 2, w, 1, tint(color, .34 if self.underMouse() else .18))
            p.fillRect(0, h - 1, w, 1, tint("#FFFFFF", .085))


class Telemetry(QWidget):
    """One baseline for colored metrics, with the full text available when elided."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set_parts(self, parts) -> None:
        self.parts = [(text, color) for text, color in parts if text]
        text = "  ·  ".join(part for part, _ in self.parts)
        self.setAccessibleName(text)
        self.setToolTip("<qt>" + escape(text) + "</qt>")
        self.update()

    def paintEvent(self, event) -> None:
        with QPainter(self) as p:
            p.setFont(self.face)
            m = p.fontMetrics()
            x, y = 0, (self.height() - m.height()) // 2 + m.ascent()
            for i, (text, color) in enumerate(self.parts):
                if i:
                    p.setPen(QColor(DIM))
                    p.drawText(x, y, "  ·  ")
                    x += m.horizontalAdvance("  ·  ")
                if x >= self.width():
                    break
                p.setPen(QColor(color))
                p.drawText(x, y, m.elidedText(text, Qt.TextElideMode.ElideRight, self.width() - x))
                x += m.horizontalAdvance(text)


class QueueView(QWidget):
    open_result = Signal(object, bool)
    show_details = Signal(object)

    def __init__(self, controller: QueueController):
        super().__init__()
        self.controller = controller
        self.appearance = Appearance()
        self.rows: dict[str, QueueRow] = {}
        self._retry_row: QueueRow | None = None
        self._moving: tuple[QueueRow, ...] = ()
        outer = box(self, True)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        outer.addWidget(self.stack, 1)
        empty = QWidget()
        center = box(empty, True, 7)
        center.addStretch()
        self.glyph = label("", "emptyIcon")
        for item in (self.glyph, label("Queue is empty", "emptyTitle"),
                     label("Paste a link above or drop a text file to begin.", "hint")):
            center.addWidget(item, alignment=Qt.AlignmentFlag.AlignCenter)
        center.addStretch()
        self.stack.addWidget(empty)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        self.listing = box(content, True)
        self.listing.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(content)
        self.stack.addWidget(self.scroll)
        self.footer = frame("footer")
        self.line = box(self.footer, gap=12)
        self.summary = ElidedLabel("0 TASKS", "summary")
        self.clear = button("", "quiet", "clear")
        self.clear.setToolTip("Clear finished")
        self.clear.setAccessibleName("Clear finished")
        self.clear.hide()
        self.clear.clicked.connect(controller.clear_finished)
        self.disk = label("DISK: —", "disk")
        self.speed = label("IDLE", "speed")
        self.line.addWidget(self.summary, 1)
        for field in (self.clear, self.disk, self.speed):
            self.line.addWidget(field)
        outer.addWidget(self.footer)
        self._reader = DiskSpace()
        self._reader.measured.connect(self._measured, Qt.ConnectionType.QueuedConnection)
        self._reader.file_size.connect(self._file_size, Qt.ConnectionType.QueuedConnection)
        self._version = 0
        self._path = None
        self.motion = QTimer(self)
        self.motion.setInterval(40)
        self.motion.timeout.connect(self._tick)
        controller.jobs_removed.connect(self.remove)
        controller.job_changed.connect(self.refresh)

    def fit(self, appearance: Appearance) -> None:
        self.appearance = appearance
        p = appearance.px
        self.glyph.setPixmap(icon("download", appearance.colors.accent).pixmap(QSize(p(30), p(30))))
        self.footer.setFixedHeight(p(38))
        self.line.setContentsMargins(p(20), 0, p(20), 0)
        self.line.setSpacing(p(14))
        self.clear.setIconSize(QSize(p(14), p(14)))
        for row in self.rows.values():
            row.fit(appearance)

    def disk_space(self, path: Path, *, force: bool = False) -> None:
        if self._path == path and not force:
            return
        self._path = path
        self._version += 1
        reader, version = self._reader, self._version
        QThreadPool.globalInstance().start(lambda: reader.read(version, path))

    @Slot(int, str)
    def _measured(self, generation: int, text: str) -> None:
        if generation == self._version:
            self.disk.setText("DISK: " + text)

    @Slot(str, str)
    def _file_size(self, job_id: str, size: str) -> None:
        if row := self.rows.get(job_id):
            row.final_size = size
            row._metrics()

    def retry(self, row: QueueRow) -> None:
        # enqueue emits QUEUED synchronously on the GUI thread. Retain the
        # widget and list position, but give the worker a fresh cancellation
        # token and job ID so late events cannot affect this attempt.
        self._retry_row = row
        try:
            self.controller.retry(row.job.job_id)
        finally:
            self._retry_row = None

    @Slot(Job)
    def refresh(self, job: Job) -> None:
        if not isinstance(job.request, DownloadRequest):
            return
        row = self.rows.get(job.job_id)
        if (row is None and self._retry_row and job.state is JobState.QUEUED
                and self._retry_row.job.request is job.request):
            row, self._retry_row = self._retry_row, None
            self.controller.jobs.pop(row.job.job_id, None)
            row.job = job
            self.rows = {item.job.job_id: item for item in self.rows.values()}
        changed = row is None or row._stage != job.state
        if row is None:
            row = self.rows[job.job_id] = QueueRow(self, job)
            self.listing.addWidget(row)
            self.stack.setCurrentWidget(self.scroll)
        else:
            row.refresh()
        if changed:
            self._summarize()
            if job.state is JobState.COMPLETED and job.result and job.result.output_files:
                # The last progress event may describe one audio fragment rather
                # than the final muxed file. Read final sizes off the UI thread.
                reader, key, paths = self._reader, job.job_id, job.result.output_files
                QThreadPool.globalInstance().start(lambda: reader.measure_output(key, paths))
            if job.result and self._path:
                self.disk_space(self._path, force=True)
        if job.state is JobState.DOWNLOADING:
            speed = job.progress.speed_bps if job.progress else None
            self.speed.setText(_size(speed) + "/s" if speed is not None else "IDLE")

    @Slot(object)
    def remove(self, job_ids: tuple[str, ...]) -> None:
        for job_id in job_ids:
            row = self.rows.pop(job_id, None)
            if row:
                self.listing.removeWidget(row)
                row.hide()
                row.deleteLater()
        self.stack.setCurrentIndex(int(bool(self.rows)))
        self._summarize()

    def _summarize(self) -> None:
        counts = Counter(_display_state(row.job) for row in self.rows.values())
        total = len(self.rows)
        parts = [f"{total} TASK" + ("" if total == 1 else "S")]
        for state in (JobState.DOWNLOADING, JobState.POSTPROCESSING, JobState.QUEUED, JobState.CANCELLING,
                      JobState.COMPLETED, JobState.PARTIAL, JobState.FAILED, JobState.CANCELLED):
            if counts[state]:
                name = "MUXING" if state is JobState.POSTPROCESSING else state.value.upper()
                parts.append(f"{counts[state]} {name}")
        summary = " · ".join(parts)
        self.summary.setText(summary)
        self.summary.setToolTip(summary)
        self.clear.setVisible(any(row.job.result for row in self.rows.values()))
        if not counts[JobState.DOWNLOADING]:
            self.speed.setText("IDLE")
        self._animate()

    def _animate(self) -> None:
        self._moving = tuple(r for r in self.rows.values()
                             if r.job.state in (JobState.DOWNLOADING, JobState.POSTPROCESSING))
        if self._moving and self.isVisible():
            if not self.motion.isActive():
                self.motion.start()
        else:
            self.motion.stop()

    def _tick(self) -> None:
        if self.window().isMinimized():
            return
        for row in self._moving:
            if not row.visibleRegion().isEmpty():
                row.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._animate()

    def hideEvent(self, event) -> None:
        self.motion.stop()
        super().hideEvent(event)
