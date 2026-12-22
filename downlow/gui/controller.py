"""GUI-thread queue state. At most one engine operation runs at a time."""
import os
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, QThreadPool, Signal, Slot

from downlow import (
    CompletedEvent, DownloadEngine, DownloadError, DownloadEvent, DownloadMode,
    DownloadRequest, DownloadResult, DownloadStatus, ErrorEvent, ProgressEvent, Settings,
    Stage, StageEvent, StartedEvent, ToolSet, WarningEvent, discover_tools, load_settings,
    save_cookie_browser, save_settings,
)

from .worker import CookiePrompt, InspectionRequest, InspectionResult, JobWorker


class JobState(Enum):
    QUEUED = "Queued"
    INSPECTING = "Fetching"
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


def read_profile(config_file: Path | None = None) -> tuple[Settings, Settings, list[str]]:
    """Read the startup config before Qt starts, keeping environment overrides separate."""
    warnings = []
    preferences = load_settings(config_file, environ={}, warn=warnings.append)
    effective = load_settings(config_file) if any(key.startswith("YT_") for key in os.environ) else preferences
    return preferences, effective, warnings


class QueueController(QObject):
    job_changed = Signal(Job)
    jobs_removed = Signal(object)
    inspection_ready = Signal(InspectionResult)
    cookie_requested = Signal(CookiePrompt)
    browser_remembered = Signal(str)
    download_defaults_changed = Signal()
    preferences_saved = Signal(str)
    tools_ready = Signal()
    _discovered = Signal(object, str)
    _written = Signal(object, object, str)
    notice = Signal(str)
    idle = Signal()

    def __init__(
        self, engine: DownloadEngine | None = None, *, config_file: Path | None = None,
        parent: QObject | None = None, profile: tuple[Settings, Settings, list[str]] | None = None,
        engine_factory: Callable[[ToolSet], DownloadEngine] = DownloadEngine,
    ):
        super().__init__(parent)
        self.engine = engine
        self._engine_factory = engine_factory
        self.tools = engine.tools if engine is not None else ToolSet(None)
        self.config_file = config_file
        self._preferences, self.settings, self.startup_warnings = profile or read_profile(config_file)
        self.jobs: dict[str, Job] = {}
        self._pending: deque[str] = deque()
        self._worker: JobWorker | None = None
        self._session_dirs: dict[str, Path] = {}
        self._pending_browser = ""
        self._stopping = False
        # Join our own background work at shutdown without waiting for unrelated Qt tasks.
        self._io = QThreadPool(self)
        self._io.setMaxThreadCount(1)
        self._written.connect(self._apply_write, Qt.ConnectionType.QueuedConnection)
        if engine is None:
            self._discovered.connect(self._set_tools, Qt.ConnectionType.QueuedConnection)
            self._io.start(self._discover)

    def _discover(self) -> None:
        try:
            tools = discover_tools()
        except Exception as exc:
            self._discovered.emit(ToolSet(None), f"Could not locate download tools: {exc}")
            return
        self._discovered.emit(tools, "")

    @Slot(object, str)
    def _set_tools(self, tools: ToolSet, error: str) -> None:
        if self._stopping:
            return
        if error:
            self.startup_warnings.append(error)
        self.tools = tools
        self.engine = self._engine_factory(tools)
        self.tools_ready.emit()
        if self._pending and not self.busy:
            self._start_next()

    @property
    def busy(self) -> bool:
        return self._worker is not None

    def output_dir(self, mode: DownloadMode) -> Path:
        return self.settings.video_dir if mode is DownloadMode.VIDEO else self.settings.music_dir

    def set_output_dir(self, mode: DownloadMode, path: Path) -> None:
        """Keep separate session defaults. Already queued requests are immutable."""
        if "\x00" in str(path):
            raise ValueError("The output folder contains a null character.")
        if path.parts[:1] == ("~",):
            path = Path.home().joinpath(*path.parts[1:])
        elif path.parts and path.parts[0].startswith("~"):
            # A named-user lookup can involve a network directory service.
            raise ValueError("Use ~/ for your home folder or enter the full path.")
        if path != self.output_dir(mode):
            key = "video_dir" if mode is DownloadMode.VIDEO else "music_dir"
            self._session_dirs[key] = path
            self.settings = replace(self.settings, **self._session_dirs)

    def preferences(self) -> Settings:
        return self._preferences

    def save_preferences(self, settings: Settings) -> None:
        # A successful retry may have queued its write while the editor was open.
        if self._pending_browser and settings.cookies.browser == self._preferences.cookies.browser:
            settings = replace(settings, cookies=replace(settings.cookies, browser=self._pending_browser))
        self._io.start(lambda: self._write(settings))

    def _write(self, change: Settings | str) -> None:
        """Serialize settings and remembered-browser writes away from the event loop."""
        try:
            if isinstance(change, str):
                save_cookie_browser(change, self.config_file)
            else:
                change = replace(
                    change, video_dir=change.video_dir.expanduser(), music_dir=change.music_dir.expanduser(),
                )
                save_settings(change, self.config_file)
            effective = load_settings(self.config_file, warn=self.notice.emit)
        except Exception as exc:
            self._written.emit(change, None, str(exc) or type(exc).__name__)
            return
        self._written.emit(change, effective, "")

    @Slot(object, object, str)
    def _apply_write(self, change: Settings | str, effective: Settings | None, error: str) -> None:
        if isinstance(change, str):
            if self._pending_browser == change:
                self._pending_browser = ""
            if effective is None:
                self.notice.emit(f"Could not save browser preference: {error}")
                return
            cookies = replace(self._preferences.cookies, browser=change)
            self._preferences = replace(self._preferences, cookies=cookies)
            self.settings = replace(self.settings, cookies=effective.cookies)
            self.browser_remembered.emit(change)
            return
        if effective is None:
            self.preferences_saved.emit(error)
            return
        previous, self._preferences = self._preferences, change
        # A display preference shouldn't reset session paths or cancel an inspection.
        if change == replace(previous, ui_scale=change.ui_scale):
            self.settings = replace(self.settings, ui_scale=change.ui_scale)
        else:
            for key in tuple(self._session_dirs):
                if getattr(change, key) != getattr(previous, key):
                    del self._session_dirs[key]
            self.settings = replace(effective, **self._session_dirs)
            self.download_defaults_changed.emit()
        self.preferences_saved.emit("")

    def inspect(self, url: str) -> str:
        return self.enqueue(InspectionRequest(url, self.settings.cookies))

    def enqueue(self, request: DownloadRequest | InspectionRequest, *, title: str = "") -> str:
        job = Job(uuid4().hex, request, title=title)
        self._queue(job)
        return job.job_id

    def _queue(self, job: Job) -> None:
        self.jobs[job.job_id] = job
        self._pending.append(job.job_id)
        self.job_changed.emit(job)
        if self.engine is not None and not self.busy:
            self._start_next()

    @Slot(str)
    def retry(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if job and job.state in (JobState.CANCELLED, JobState.FAILED, JobState.PARTIAL):
            # The row keeps its identity and position. The attempt gets a fresh
            # state, worker and cancellation token once the old worker exits.
            self._queue(Job(job_id, job.request, title=job.title))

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
        if job_id in self._pending:
            self._pending.remove(job_id)
            job.state = JobState.CANCELLED
            job.result = DownloadResult(DownloadStatus.CANCELLED, 130)
        elif self._worker and self._worker.job_id == job_id:
            self._worker.cancel()
            job.state = JobState.CANCELLING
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
        self._stopping = True
        self.cancel_all()
        if self._worker:
            self._worker.wait()
        self._io.waitForDone()

    @Slot(CookiePrompt)
    def _on_prompt(self, prompt: CookiePrompt) -> None:
        job = self.jobs.get(prompt.job_id)
        if job and job.cancellable and not self._stopping:
            self.cookie_requested.emit(prompt)
        else:
            prompt.answer(None)

    @Slot(InspectionResult)
    def _on_inspected(self, result: InspectionResult) -> None:
        job = self.jobs.get(result.job_id)
        if job and job.cancellable and not self._stopping:
            self.inspection_ready.emit(result)

    @Slot(object)
    def _on_event(self, event: DownloadEvent) -> None:
        job = self.jobs.get(event.job_id)
        if job is None or job.result is not None:
            return
        # Keep fetched titles and batch/playlist labels. Some completed downloads
        # only report a final filename, for example when the file already exists.
        if not job.title and isinstance(job.request, DownloadRequest) and job.request.single:
            if isinstance(event, ProgressEvent):
                job.title = event.title
            elif isinstance(event, CompletedEvent) and event.result.output_files:
                job.title = event.result.output_files[0].stem
        if isinstance(event, CompletedEvent):
            job.result = event.result
            job.state = _OUTCOMES[event.result.status]
            job.error = event.result.error
            # The card may be cleared as soon as we publish its terminal state.
            worker = self._worker
            if worker and job.state in (JobState.FAILED, JobState.PARTIAL):
                job.diagnostics = worker.diagnostics
            if worker and worker.remember_browser and job.state is JobState.COMPLETED:
                browser = worker.remember_browser
                self._pending_browser = browser
                self._io.start(lambda: self._write(browser))
        elif not job.cancellable:
            return
        elif isinstance(event, StartedEvent):
            inspecting = isinstance(job.request, InspectionRequest)
            job.state = JobState.INSPECTING if inspecting else JobState.DOWNLOADING
        elif isinstance(event, StageEvent):
            if event.stage is Stage.DOWNLOADING and job.state is JobState.POSTPROCESSING:
                job.progress = None
            job.state = _STAGES[event.stage]
        elif isinstance(event, ProgressEvent):
            job.progress = event
        elif isinstance(event, WarningEvent):
            job.warning = event.message
        elif isinstance(event, ErrorEvent):
            job.error = event.error
        self.job_changed.emit(job)

    @Slot()
    def _on_finished(self) -> None:
        # Qt delivers queued events from this worker in order, including completion.
        worker = self._worker
        if worker is None or worker is not self.sender():
            return
        worker.deleteLater()
        self._worker = None
        self._start_next()
