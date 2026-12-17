"""Render structured queue state without reading process diagnostics."""
from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QProgressBar,
    QPushButton, QSizePolicy, QStackedLayout, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from downlow import DownloadMode, DownloadRequest

from .controller import Job, JobState
from .style import ACCENT, AMBER, DANGER, MUTED, icon

MODES = {
    DownloadMode.VIDEO: "Video",
    DownloadMode.AUDIO_MP3: "Audio MP3",
    DownloadMode.AUDIO_ORIGINAL: "Audio Original",
    DownloadMode.AUDIO_BOTH: "Audio Both",
}
_COLORS = {
    JobState.COMPLETED: ACCENT, JobState.DOWNLOADING: ACCENT,
    JobState.INSPECTING: ACCENT, JobState.POSTPROCESSING: ACCENT,
    JobState.FAILED: DANGER, JobState.PARTIAL: AMBER,
}


def _speed(value: float) -> str:
    for unit in ("B/s", "KiB/s", "MiB/s", "GiB/s"):
        if value < 1024 or unit == "GiB/s":
            return f"{value:.1f} {unit}"
        value /= 1024


def _eta(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:" if hours else "") + f"{minutes:02}:{seconds:02}"


class TransferBar(QWidget):
    def __init__(self):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName("Transfer progress")
        self.label = QLabel()
        self.label.setObjectName("hint")
        layout.addWidget(self.bar, 1)
        layout.addWidget(self.label)

    def refresh(self, job: Job) -> None:
        progress = job.progress
        percent = None
        if job.state is JobState.COMPLETED:
            percent = 100
        elif progress and progress.total_bytes and progress.downloaded_bytes is not None:
            percent = min(100, int(100 * progress.downloaded_bytes / progress.total_bytes))
        busy = job.state in (JobState.DOWNLOADING, JobState.INSPECTING, JobState.POSTPROCESSING)
        self.bar.setRange(0, 0 if busy and percent is None else 100)
        self.bar.setValue(percent or 0)
        estimate = "~" if progress and progress.estimated and busy else ""
        self.label.setText(f"{estimate}{percent}%" if percent is not None else "—")


class SourceDelegate(QStyledItemDelegate):
    """Elide the title and URL separately without adding widgets to every row."""

    def paint(self, painter, option, index) -> None:
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        title, _, detail = (index.data() or "").partition("\n")
        item.text = ""
        item.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, item.widget)
        painter.save()
        area = item.rect.adjusted(10, 6, -8, -6)
        area.setHeight(area.height() // 2)
        font = item.font
        secondary = item.palette.text().color()
        for text, color, size in ((title, "#ecf0f5", 14), (detail, secondary, 13)):
            font.setPixelSize(size)
            painter.setFont(font)
            painter.setPen(QColor(color))
            elided = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, area.width())
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter, elided)
            area.translate(0, area.height())
        painter.restore()


class Activity(QFrame):
    cancel_requested = Signal(str)
    retry_requested = Signal(str)
    details_requested = Signal(str)
    open_requested = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self.setObjectName("activity")
        self.rows: dict[str, int] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 14, 1, 8)
        layout.setSpacing(12)
        header = QHBoxLayout()
        header.setContentsMargins(17, 0, 17, 0)
        title = QLabel("Activity")
        title.setObjectName("heading")
        self.count = QLabel("0")
        self.count.setObjectName("count")
        self.summary = QLabel()
        self.summary.setObjectName("hint")
        self.clear_button = QPushButton("Clear finished")
        self.clear_button.setObjectName("quiet")
        self.clear_button.setToolTip("Remove finished jobs from the list. Files are kept.")
        self.clear_button.setEnabled(False)
        header.addWidget(title)
        header.addWidget(self.count)
        header.addStretch()
        header.addWidget(self.summary)
        header.addWidget(self.clear_button)
        layout.addLayout(header)

        self.stack = QStackedLayout()
        layout.addLayout(self.stack)
        empty = QWidget()
        empty.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        center = QVBoxLayout(empty)
        center.setContentsMargins(0, 0, 0, 0)
        self.symbol = QLabel()
        self.symbol.setObjectName("emptyIcon")
        self.symbol.setFixedSize(54, 54)
        self.symbol.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.symbol.setPixmap(icon("queue", ACCENT).pixmap(28, 28))
        heading = QLabel("Your queue is empty")
        heading.setObjectName("heading")
        hint = QLabel("Add a link above to start downloading.")
        hint.setObjectName("hint")
        center.addStretch()
        center.addWidget(self.symbol, alignment=Qt.AlignmentFlag.AlignCenter)
        center.addSpacing(5)
        center.addWidget(heading, alignment=Qt.AlignmentFlag.AlignCenter)
        center.addWidget(hint, alignment=Qt.AlignmentFlag.AlignCenter)
        center.addStretch()
        self.stack.addWidget(empty)

        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName("Job activity")
        self.table.setItemDelegateForColumn(0, SourceDelegate(self.table))
        self.table.setHorizontalHeaderLabels(["Source", "Stage", "Progress", "Speed", "ETA", ""])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(56)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        columns = self.table.horizontalHeader()
        columns.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        columns.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        columns.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate((130, 140, 103, 76, 162), start=1):
            self.table.setColumnWidth(column, width)
        self.stack.addWidget(self.table)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        compact = self.height() < 190
        self.symbol.setVisible(not compact)
        self.layout().setSpacing(4 if compact else 12)
        self.layout().setContentsMargins(1, 6 if compact else 14, 1, 4 if compact else 8)
        self.table.setColumnWidth(2, max(122, self.width() // 6))

    @Slot(object)
    def remove_jobs(self, job_ids: tuple[str, ...]) -> None:
        removed = (self.rows.pop(key) for key in job_ids if key in self.rows)
        for row in sorted(removed, reverse=True):
            self.table.removeRow(row)
        self.rows = {key: index for index, key in enumerate(self.rows)}
        self.count.setText(str(len(self.rows)))
        self.clear_button.setEnabled(False)
        if not self.rows:
            self.stack.setCurrentIndex(0)

    def _add(self, job: Job) -> int:
        row = self.table.rowCount()
        self.rows[job.job_id] = row
        self.table.insertRow(row)
        self.count.setText(str(row + 1))
        self.stack.setCurrentWidget(self.table)
        for column in (0, 1, 3, 4):
            self.table.setItem(row, column, QTableWidgetItem())
        self.table.setCellWidget(row, 2, TransferBar())
        self.table.setCellWidget(row, 5, JobActions(self, job.job_id))
        return row

    def refresh(self, job: Job) -> None:
        req = job.request
        if not isinstance(req, DownloadRequest):
            return
        row = self.rows.get(job.job_id)
        if row is None:
            row = self._add(job)
        title = " ".join(job.title.splitlines()) or MODES[req.mode]
        url = req.targets[0]
        if req.playlist:
            title += "  ·  Playlist"
        elif len(req.targets) > 1:
            title += f"  ·  {len(req.targets)} links"
        p = job.progress
        if p and p.playlist_index:
            title += f"  ·  {p.playlist_index}/{p.playlist_count or '?'}"
        message = job.error.message if job.error else job.warning
        source = self.table.item(row, 0)
        source.setText(f"{title}\n{' '.join(message.splitlines()) or url}")
        source.setToolTip(f"{title}\n{url}\n{message}".strip())
        source.setForeground(QColor(DANGER if job.error else AMBER if message else MUTED))
        stage = self.table.item(row, 1)
        stage.setText(job.state.value)
        stage.setForeground(QColor(_COLORS.get(job.state, MUTED)))
        self.table.cellWidget(row, 2).refresh(job)
        live = p if job.state is JobState.DOWNLOADING else None
        self.table.item(row, 3).setText(_speed(live.speed_bps) if live and live.speed_bps is not None else "—")
        self.table.item(row, 4).setText(_eta(live.eta_seconds) if live and live.eta_seconds is not None else "—")
        self.table.cellWidget(row, 5).refresh(job)
        if job.result is not None:
            self.clear_button.setEnabled(True)


class JobActions(QWidget):
    """Use job IDs so clearing an earlier row cannot redirect a button."""

    def __init__(self, activity: Activity, job_id: str):
        super().__init__()
        self.setObjectName("actions")
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 10, 0)
        box.setSpacing(6)
        box.addStretch()
        self.cancel = QPushButton("Cancel")
        self.cancel.setObjectName("cancel")
        self.cancel.clicked.connect(lambda: activity.cancel_requested.emit(job_id))
        self.retry = QPushButton("Retry")
        self.retry.clicked.connect(lambda: activity.retry_requested.emit(job_id))
        self.details = QPushButton("Details")
        self.details.clicked.connect(lambda: activity.details_requested.emit(job_id))
        self.open_file = QPushButton("Open file")
        self.open_file.clicked.connect(lambda: activity.open_requested.emit(job_id, True))
        self.folder = QPushButton(icon("folder"), "")
        self.folder.setAccessibleName("Open folder")
        self.folder.setToolTip("Open containing folder")
        self.folder.clicked.connect(lambda: activity.open_requested.emit(job_id, False))
        for button in (self.cancel, self.retry, self.details, self.open_file, self.folder):
            box.addWidget(button)

    def refresh(self, job: Job) -> None:
        failed = job.state in (JobState.FAILED, JobState.PARTIAL)
        complete = job.state is JobState.COMPLETED
        self.cancel.setVisible(job.result is None)
        self.cancel.setEnabled(job.cancellable)
        self.retry.setVisible(failed or job.state is JobState.CANCELLED)
        self.details.setVisible(failed)
        self.folder.setVisible(complete)
        self.open_file.setVisible(complete and job.result is not None and len(job.result.output_files) == 1)
