"""Run one core operation on a background thread without a Qt event loop."""
import re
from collections import deque
from dataclasses import dataclass, field
from threading import Event, Lock

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot

from downlow import (
    Cancelled, CompletedEvent, CookieSettings, DiagnosticEvent, DownloadEngine, DownloadError,
    DownloadEvent, DownloadRequest, DownloadResult, DownloadStatus, ErrorCode,
    ErrorEvent, InspectionError, ProgressEvent, StageEvent, StartedEvent,
    VideoMetadata, WarningEvent,
)
from downlow.diagnostics import redact_cookie_line


def redact_diagnostics(text: str) -> str:
    """Filter each line before buffering it or copying it to the clipboard."""
    text = "\n".join(redact_cookie_line(line) for line in text.splitlines())
    return re.sub(r"https?://\S+", "[URL]", text.strip(), flags=re.I)


@dataclass(frozen=True, slots=True)
class InspectionRequest:
    url: str
    cookies: CookieSettings


@dataclass(frozen=True, slots=True)
class InspectionResult:
    job_id: str
    url: str
    metadata: VideoMetadata
    cookies: CookieSettings


@dataclass(slots=True)
class CookiePrompt:
    """One reply from the UI. The engine holds no locks during this callback."""

    job_id: str
    error: DownloadError
    browser: str | None = None
    remember: bool = False
    _answered: Event = field(default_factory=Event)

    def answer(self, browser: str | None, remember: bool = False) -> None:
        if not self._answered.is_set():
            self.browser = browser
            self.remember = remember
            self._answered.set()

    def wait(self, cancel: Event) -> str | None:
        while not self._answered.wait(0.05):
            if cancel.is_set():
                return None
        return None if cancel.is_set() else self.browser


class JobWorker(QThread):
    """One-shot worker with a single pending progress sample per job."""

    job_started = Signal(StartedEvent)
    stage_changed = Signal(StageEvent)
    progress = Signal(ProgressEvent)
    _progress_pending = Signal()
    warning = Signal(WarningEvent)
    error = Signal(ErrorEvent)
    completed = Signal(CompletedEvent)
    inspected = Signal(InspectionResult)
    cookie_requested = Signal(CookiePrompt)

    def __init__(
        self, engine: DownloadEngine, job_id: str,
        request: DownloadRequest | InspectionRequest, parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.engine = engine
        self.job_id = job_id
        self.request = request
        self.cancel_event = Event()
        self.remember_browser: str | None = None
        self._private = request.cookies != CookieSettings()
        self._diagnostics: deque[str] = deque(maxlen=64)
        self._last_error: DownloadError | None = None
        self._completed = False
        self._progress_lock = Lock()
        self._pending_progress: ProgressEvent | None = None
        # Arm once per burst. An idle or post-processing job never polls Qt.
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._flush_progress)
        self._progress_pending.connect(self._timer.start, Qt.ConnectionType.QueuedConnection)
        self.finished.connect(self._timer.stop)

    def cancel(self) -> None:
        # A queued slot cannot interrupt a synchronous engine call.
        self.cancel_event.set()

    @property
    def diagnostics(self) -> str:
        return "\n".join(self._diagnostics)[-16384:]

    def _retry(self, error: DownloadError) -> str | None:
        if self.cancel_event.is_set():
            return None
        prompt = CookiePrompt(self.job_id, error)
        self.cookie_requested.emit(prompt)
        browser = prompt.wait(self.cancel_event)
        if browser:
            self._private = True
            self._diagnostics.clear()
        if prompt.remember:
            self.remember_browser = browser
        return browser

    @Slot()
    def _flush_progress(self) -> None:
        with self._progress_lock:
            latest = self._pending_progress
            self._pending_progress = None
            if latest is not None:
                # Queue the sample before a worker-side stage flush can overtake it.
                self.progress.emit(latest)

    def _forward(self, event: DownloadEvent) -> None:
        if isinstance(event, DiagnosticEvent):
            # Authenticated jobs use the engine's fixed error summaries only.
            if self._private:
                return
            line = redact_diagnostics(event.text)
            if line:
                self._diagnostics.append(line[-512:])
            return
        if isinstance(event, ProgressEvent):
            with self._progress_lock:
                first = self._pending_progress is None
                self._pending_progress = event
            if event.finished:
                self._flush_progress()
            elif first:
                self._progress_pending.emit()
            return
        if isinstance(event, (StageEvent, WarningEvent, ErrorEvent, CompletedEvent)):
            self._flush_progress()
        if isinstance(event, StartedEvent):
            self.job_started.emit(event)
        elif isinstance(event, StageEvent):
            self.stage_changed.emit(event)
        elif isinstance(event, WarningEvent):
            self.warning.emit(event)
        elif isinstance(event, ErrorEvent):
            self._last_error = event.error
            self.error.emit(event)
        elif isinstance(event, CompletedEvent):
            self._completed = True
            self.completed.emit(event)

    def _inspect(self, request: InspectionRequest) -> DownloadResult:
        self.job_started.emit(StartedEvent(self.job_id))
        with self.engine.inspect(
            request.url, cookies=request.cookies, job_id=self.job_id,
            cancel=self.cancel_event, emit=self._forward, retry_browser=self._retry,
        ) as info:
            # Never send a path owned by the temporary inspection context to Qt.
            snapshot = InspectionResult(self.job_id, request.url, info.metadata, info.cookies)
        if self.cancel_event.is_set():
            raise Cancelled
        self.inspected.emit(snapshot)
        return DownloadResult(DownloadStatus.SUCCESS, 0)

    def run(self) -> None:
        try:
            if isinstance(self.request, InspectionRequest):
                result = self._inspect(self.request)
            else:
                result = self.engine.download(
                    self.request, job_id=self.job_id, cancel=self.cancel_event,
                    emit=self._forward, retry_browser=self._retry,
                )
        except Cancelled:
            result = DownloadResult(DownloadStatus.CANCELLED, 130)
        except InspectionError as exc:
            result = DownloadResult(DownloadStatus.FAILED, 1, exc.error)
        except Exception as exc:
            # An exception crossing QThread.run would leave the queue in limbo.
            message = "Authenticated operation failed." if self._private else redact_diagnostics(str(exc))
            error = DownloadError(ErrorCode.PROCESS_ERROR, message or type(exc).__name__)
            result = DownloadResult(DownloadStatus.FAILED, 1, error)

        if not self._completed:
            self._flush_progress()
            if result.error and result.error != self._last_error:
                self.error.emit(ErrorEvent(self.job_id, result.error))
            self.completed.emit(CompletedEvent(self.job_id, result))
