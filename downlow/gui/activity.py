"""Render structured queue state without reading process diagnostics."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QProgressBar,
    QPushButton, QSizePolicy, QStackedLayout, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from downlow import DownloadMode

from .controller import Job, JobState
from .style import ACCENT, AMBER, DANGER, MUTED, icon
from .worker import InspectionRequest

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


class Activity(QFrame):
    cancel_requested = Signal(str)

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
        header.addWidget(title)
        header.addWidget(self.count)
        header.addStretch()
        header.addWidget(self.summary)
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
        self.table.setHorizontalHeaderLabels(["Source", "Stage", "Progress", "Speed", "ETA", ""])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(60)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        columns = self.table.horizontalHeader()
        columns.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        columns.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        columns.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate((140, 165, 112, 82, 96), start=1):
            self.table.setColumnWidth(column, width)
        self.stack.addWidget(self.table)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.symbol.setVisible(self.height() >= 190)

    def _add(self, job: Job) -> int:
        row = self.table.rowCount()
        self.rows[job.job_id] = row
        self.table.insertRow(row)
        self.count.setText(str(row + 1))
        self.stack.setCurrentWidget(self.table)
        for column in (0, 1, 3, 4):
            self.table.setItem(row, column, QTableWidgetItem())
        self.table.setCellWidget(row, 2, TransferBar())
        action = QWidget()
        box = QHBoxLayout(action)
        box.setContentsMargins(3, 0, 11, 0)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("cancel")
        cancel.clicked.connect(lambda: self.cancel_requested.emit(job.job_id))
        box.addWidget(cancel)
        self.table.setCellWidget(row, 5, action)
        return row

    def refresh(self, job: Job) -> None:
        row = self.rows.get(job.job_id)
        if row is None:
            row = self._add(job)
        req = job.request
        if isinstance(req, InspectionRequest):
            title, url = "Inspection", req.url
        else:
            title, url = MODES[req.mode], req.targets[0]
            if req.playlist:
                title += "  ·  Playlist"
            elif len(req.targets) > 1:
                title += f"  ·  {len(req.targets)} links"
        p = job.progress
        if p and p.playlist_index:
            title += f"  ·  {p.playlist_index}/{p.playlist_count or '?'}"
        message = job.error.message if job.error else job.warning
        source = self.table.item(row, 0)
        source.setText(f"{title}\n{message or url}")
        source.setToolTip(f"{url}\n{message}".strip())
        source.setForeground(QColor(DANGER if job.error else AMBER if message else "#e6edf4"))
        stage = self.table.item(row, 1)
        stage.setText(job.state.value)
        stage.setForeground(QColor(_COLORS.get(job.state, MUTED)))
        self.table.cellWidget(row, 2).refresh(job)
        live = p if job.state is JobState.DOWNLOADING else None
        self.table.item(row, 3).setText(_speed(live.speed_bps) if live and live.speed_bps is not None else "—")
        self.table.item(row, 4).setText(_eta(live.eta_seconds) if live and live.eta_seconds is not None else "—")
        action = self.table.cellWidget(row, 5)
        action.findChild(QPushButton).setVisible(job.result is None)
        action.setEnabled(job.cancellable)
