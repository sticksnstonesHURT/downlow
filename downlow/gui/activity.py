"""Scrollable, job-ID keyed activity cards and queue controls."""
from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QScrollArea, QSizePolicy, QStackedLayout, QVBoxLayout, QWidget,
)

from downlow import DownloadRequest

from .controller import Job
from .job_card import JobCard
from .style import ACCENT, Button, icon, label


class Activity(QWidget):
    cancel_requested = Signal(str)
    retry_requested = Signal(str)
    details_requested = Signal(str)
    open_requested = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self.cards: dict[str, JobCard] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        header = QHBoxLayout()
        self.count = label("0", "count")
        self.summary = label("", "hint")
        self.clear_button = Button("Clear finished", "clear", role="quiet")
        self.clear_button.setToolTip("Remove finished jobs from the list. Files are kept.")
        self.clear_button.setEnabled(False)
        header.addWidget(label("Activity", "heading"))
        header.addWidget(self.count, alignment=Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.summary)
        header.addStretch()
        header.addWidget(self.clear_button)
        layout.addLayout(header)

        self.stack = QStackedLayout()
        layout.addLayout(self.stack, 1)
        self.empty = QFrame()
        self.empty.setObjectName("empty")
        self.empty.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        center = QVBoxLayout(self.empty)
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(7)
        self.symbol = label("", "emptyIcon")
        self.symbol.setFixedSize(54, 54)
        self.symbol.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.symbol.setPixmap(icon("download", ACCENT).pixmap(28, 28))
        heading = label("Your queue is empty", "heading")
        self.hint = label("Paste a link or drop a text file into the URL field.", "hint")
        center.addStretch()
        for item in (self.symbol, heading, self.hint):
            center.addWidget(item, alignment=Qt.AlignmentFlag.AlignCenter)
        center.addStretch()
        self.stack.addWidget(self.empty)

        self.scroll = QScrollArea()
        self.scroll.setAccessibleName("Download queue")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        self.list_layout = QVBoxLayout(content)
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.list_layout.setSpacing(10)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll.setWidget(content)
        self.stack.addWidget(self.scroll)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.symbol.setVisible(self.height() >= 198)
        self.hint.setVisible(self.height() >= 110)

    @Slot(object)
    def remove_jobs(self, job_ids: tuple[str, ...]) -> None:
        for key in job_ids:
            card = self.cards.pop(key, None)
            if card:
                self.list_layout.removeWidget(card)
                card.hide()
                card.deleteLater()
        self.count.setText(str(len(self.cards)))
        self.clear_button.setEnabled(False)
        if not self.cards:
            self.stack.setCurrentWidget(self.empty)

    def refresh(self, job: Job) -> None:
        if not isinstance(job.request, DownloadRequest):
            return
        if job.job_id in self.cards:
            self.cards[job.job_id].refresh(job)
        else:
            card = JobCard(job)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            card.cancel_requested.connect(self.cancel_requested)
            card.retry_requested.connect(self.retry_requested)
            card.details_requested.connect(self.details_requested)
            card.open_requested.connect(self.open_requested)
            self.cards[job.job_id] = card
            self.list_layout.addWidget(card)
            self.count.setText(str(len(self.cards)))
            self.stack.setCurrentWidget(self.scroll)
        if job.result is not None:
            self.clear_button.setEnabled(True)
