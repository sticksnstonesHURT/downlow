"""GUI-thread queue state. At most one engine operation runs at a time."""
from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, Signal, Slot

from downlow import (
    CompletedEvent, DownloadEngine, DownloadError, DownloadEvent, DownloadMode,
    DownloadRequest, DownloadResult, DownloadStatus, ErrorEvent, ProgressEvent, Settings,
    Stage, StageEvent, StartedEvent, WarningEvent, discover_tools, load_settings,
    save_cookie_browser, save_settings,
)

from .worker import CookiePrompt, InspectionRequest, InspectionResult, JobWorker


class JobState(Enum):
    QUEUED = "Queued"
    INSPECTING = "Inspecting"
    DOWNLOADING = "Downloading"
    POSTPROCESSING = "Post-processing"
    CANCELLING = "Cancelling"
    COMPLETED = "Completed"
    PARTIAL = "Partial"
    CANCELLED = "Cancelled"
    FAILED = "Failed"


_STAGES = {
    Stage.INSPECTING: JobState.INSPECTING,
    Stage.DOWNLOADING: JobState.DOWNLOADING,
    Stage.POSTPROCESSING: JobState.POSTPROCESSING,
}
_OUTCOMES = {
    DownloadStatus.SUCCESS: JobState.COMPLETED,
    DownloadStatus.PARTIAL: JobState.PARTIAL,
    DownloadStatus.CANCELLED: JobState.CANCELLED,
    DownloadStatus.FAILED: JobState.FAILED,
}


@dataclass(slots=True)
class Job:
    job_id: str
    request: DownloadRequest | InspectionRequest
    state: JobState = JobState.QUEUED
    progress: ProgressEvent | None = None
    warning: str = ""
    error: DownloadError | None = None
    result: DownloadResult | None = None
    title: str = ""
    diagnostics: str = ""

    @property
    def cancellable(self) -> bool:
        return self.result is None and self.state is not JobState.CANCELLING


class QueueController(QObject):
    job_changed = Signal(Job)
    jobs_removed = Signal(object)
    inspection_ready = Signal(InspectionResult)
    cookie_requested = Signal(CookiePrompt)
    browser_remembered = Signal(str)
    download_defaults_changed = Signal()
    notice = Signal(str)
    idle = Signal()

    def __init__(
        self, engine: DownloadEngine | None = None, *, config_file: Path | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.engine = engine if engine is not None else DownloadEngine(discover_tools())
        self.tools = self.engine.tools
        self.config_file = config_file
        self.startup_warnings: list[str] = []
        self.settings = load_settings(config_file, warn=self.startup_warnings.append)
        self.jobs: dict[str, Job] = {}
        self._pending: deque[str] = deque()
        self._worker: JobWorker | None = None

    @property
    def busy(self) -> bool:
        return self._worker is not None

    def output_dir(self, mode: DownloadMode) -> Path:
        return self.settings.video_dir if mode is DownloadMode.VIDEO else self.settings.music_dir

    def set_output_dir(self, mode: DownloadMode, path: Path) -> None:
        """Keep separate session defaults. Already queued requests are immutable."""
        path = path.expanduser()
        if mode is DownloadMode.VIDEO:
            self.settings = replace(self.settings, video_dir=path)
        else:
            self.settings = replace(self.settings, music_dir=path)

    def preferences(self) -> Settings:
        # Keep temporary environment overrides out of the saved preferences.
        return load_settings(self.config_file, environ={}, warn=self.notice.emit)

    def save_preferences(self, settings: Settings) -> None:
        previous = self.preferences()
        save_settings(settings, self.config_file)
        # A display preference shouldn't reset session paths or cancel an inspection.
        if settings == replace(previous, ui_scale=settings.ui_scale):
            self.settings = replace(self.settings, ui_scale=settings.ui_scale)
            return
        self.settings = load_settings(self.config_file, warn=self.notice.emit)
        self.download_defaults_changed.emit()

    def inspect(self, url: str) -> str:
        return self.enqueue(InspectionRequest(url, self.settings.cookies))

    def enqueue(self, request: DownloadRequest | InspectionRequest, *, title: str = "") -> str:
        job = Job(uuid4().hex, request, title=title)
        self.jobs[job.job_id] = job
        self._pending.append(job.job_id)
        self.job_changed.emit(job)
        if not self.busy:
            self._start_next()
        return job.job_id

    @Slot(str)
    def retry(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if job and job.state in (JobState.CANCELLED, JobState.FAILED, JobState.PARTIAL):
            self.enqueue(job.request, title=job.title)

    @Slot()
    def clear_finished(self) -> None:
        removed = tuple(key for key, job in self.jobs.items() if job.result is not None)
        for key in removed:
            del self.jobs[key]
        self.jobs_removed.emit(removed)

    def _start_next(self) -> None:
        if not self._pending:
            self.idle.emit()
            return
        job = self.jobs[self._pending.popleft()]
        worker = JobWorker(self.engine, job.job_id, job.request, self)
        self._worker = worker
        queued = Qt.ConnectionType.QueuedConnection
        for signal in (
            worker.job_started, worker.stage_changed, worker.progress,
            worker.warning, worker.error, worker.completed,
        ):
            signal.connect(self._on_event, queued)
        worker.inspected.connect(self._on_inspected, queued)
        worker.cookie_requested.connect(self._on_prompt, queued)
        worker.finished.connect(self._on_finished, queued)
        worker.start()

    def cancel(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if job is None or not job.cancellable:
            return
        if self._worker and self._worker.job_id == job_id:
            self._worker.cancel()
            job.state = JobState.CANCELLING
        else:
            self._pending.remove(job_id)
            job.state = JobState.CANCELLED
            job.result = DownloadResult(DownloadStatus.CANCELLED, 130)
        self.job_changed.emit(job)

    @Slot()
    def cancel_all(self) -> None:
        for job_id in tuple(self._pending):
            self.cancel(job_id)
        if self._worker:
            self.cancel(self._worker.job_id)

    @Slot()
    def shutdown(self) -> None:
        """Fallback for application exit after Qt stops delivering queued calls."""
        self.cancel_all()
        if self._worker:
            self._worker.wait()

    @Slot(CookiePrompt)
    def _on_prompt(self, prompt: CookiePrompt) -> None:
        if self.jobs[prompt.job_id].cancellable:
            self.cookie_requested.emit(prompt)
        else:
            prompt.answer(None)

    @Slot(InspectionResult)
    def _on_inspected(self, result: InspectionResult) -> None:
        if self.jobs[result.job_id].cancellable:
            self.inspection_ready.emit(result)

    @Slot(object)
    def _on_event(self, event: DownloadEvent) -> None:
        job = self.jobs.get(event.job_id)
        if job is None:
            return
        if isinstance(event, CompletedEvent):
            job.result = event.result
            job.state = _OUTCOMES[event.result.status]
            job.error = event.result.error
            # The card may be cleared as soon as we publish its terminal state.
            worker = self._worker
            if worker and job.state in (JobState.FAILED, JobState.PARTIAL):
                job.diagnostics = worker.diagnostics
            if worker and worker.remember_browser and job.state is JobState.COMPLETED:
                self._remember_browser(worker.remember_browser)
        elif not job.cancellable:
            return
        elif isinstance(event, StartedEvent):
            inspecting = isinstance(job.request, InspectionRequest)
            job.state = JobState.INSPECTING if inspecting else JobState.DOWNLOADING
        elif isinstance(event, StageEvent):
            job.state = _STAGES[event.stage]
        elif isinstance(event, ProgressEvent):
            job.progress = event
        elif isinstance(event, WarningEvent):
            job.warning = event.message
        elif isinstance(event, ErrorEvent):
            job.error = event.error
        self.job_changed.emit(job)

    def _remember_browser(self, browser: str) -> None:
        try:
            save_cookie_browser(browser, self.config_file)
            saved = load_settings(self.config_file, warn=self.notice.emit)
            self.settings = replace(self.settings, cookies=saved.cookies)
            self.browser_remembered.emit(browser)
        except OSError as exc:
            self.notice.emit(f"Could not save browser preference: {exc}")

    @Slot()
    def _on_finished(self) -> None:
        # Qt delivers queued events from this worker in order, including completion.
        worker = self._worker
        assert worker is not None
        worker.deleteLater()
        self._worker = None
        self._start_next()
