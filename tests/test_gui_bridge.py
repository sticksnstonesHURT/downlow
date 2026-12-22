"""Headless tests for the controller and worker bridge using Qt's event queue."""
import threading
import time
from unittest.mock import Mock

import pytest

pytest.importorskip("PySide6", reason="optional desktop dependencies are not installed")

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, Slot
from PySide6.QtWidgets import QApplication

from downlow import (
    Cancelled, CompletedEvent, DiagnosticEvent, DownloadEngine, DownloadError,
    DownloadRequest, DownloadResult, DownloadStatus, ErrorCode, ErrorEvent, ProgressEvent,
    Stage, StageEvent, StartedEvent, ToolSet, WarningEvent,
)
from downlow.gui.controller import JobState, QueueController
from downlow.gui.worker import JobWorker, redact_diagnostics

URL = "https://youtu.be/example"
OTHER = "https://youtu.be/other"
TOOLS = ToolSet("yt-dlp", "ffmpeg", "ffprobe", "deno")
SUCCESS = DownloadResult(DownloadStatus.SUCCESS, 0)
CANCELLED = DownloadResult(DownloadStatus.CANCELLED, 130)


@pytest.fixture(scope="module")
def app():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("QT_QPA_PLATFORM", "offscreen")
        application = QApplication.instance() or QApplication([])
        application.setStyle("Fusion")
        application.setQuitOnLastWindowClosed(False)
        assert application.platformName() == "offscreen"
        yield application


def wait_for(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            pytest.fail(f"Timed out waiting for {condition}")
        QApplication.processEvents()
        time.sleep(0.002)
    QApplication.processEvents()


@pytest.fixture
def engine():
    mock = Mock(spec=DownloadEngine)
    mock.tools = TOOLS
    mock.download.return_value = SUCCESS
    return mock


@pytest.fixture
def controller(app, engine, isolated_config):
    _, path = isolated_config
    queue = QueueController(engine, config_file=path)
    yield queue
    queue.cancel_all()
    wait_for(lambda: not queue.busy)
    queue.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class Receiver(QObject):
    def __init__(self):
        super().__init__()
        self.seen = []
        self.thread_ids = []

    @Slot(object)
    def receive(self, event):
        self.seen.append(event)
        self.thread_ids.append(threading.get_ident())


def test_worker_queued_signals_deliver_typed_events_once(app, engine, tmp_path):
    owner = threading.get_ident()
    receiver = Receiver()
    request = DownloadRequest((URL,), tmp_path)
    error = DownloadError(ErrorCode.DOWNLOAD_FAILED, "Unavailable", 7)
    result = DownloadResult(DownloadStatus.FAILED, 7, error)
    events = [
        StartedEvent("one"), StageEvent("one", Stage.DOWNLOADING),
        ProgressEvent("one", 200, 500, 100, 3, None, None),
        WarningEvent("one", "Warning"), ErrorEvent("one", error), CompletedEvent("one", result),
    ]

    def download(job, *, emit, job_id, **kwargs):
        assert job is request and job_id == "one"
        assert threading.get_ident() != owner
        emit(DiagnosticEvent(job_id, "private child output", False))
        for event in events:
            emit(event)
        return result

    engine.download.side_effect = download
    worker = JobWorker(engine, "one", request)
    for signal in (worker.job_started, worker.stage_changed, worker.progress, worker.warning,
                   worker.error, worker.completed):
        signal.connect(receiver.receive, Qt.ConnectionType.QueuedConnection)
    worker.start()
    assert worker.wait(5000)
    wait_for(lambda: len(receiver.seen) >= len(events))
    assert receiver.seen == events
    assert set(receiver.thread_ids) == {owner}


def test_worker_discards_malformed_export_warnings_before_buffering(app, engine, tmp_path):
    worker = JobWorker(engine, "private", DownloadRequest((URL,), tmp_path))
    for line in (
        "WARNING: skipping cookie file entry due to invalid length: OMITTED",
        "LoadError: invalid Netscape format cookies file: OMITTED",
        "OMITTED" + "\t" * 6, "OMITTED" + r"\t" * 6,
        "https://example.test/media?OMITTED", "Authorization: OMITTED",
    ):
        worker._forward(DiagnosticEvent("private", line, True))
        assert "OMITTED" not in redact_diagnostics(line)
    worker._forward(DiagnosticEvent("private", "ERROR: media unavailable", True))
    assert "OMITTED" not in worker.diagnostics
    assert "media unavailable" in worker.diagnostics


def test_live_cancel_and_fifo_order(controller, engine, tmp_path):
    tokens = []
    calls = []
    changes = []

    def run(request, *, job_id, emit, cancel, **kwargs):
        tokens.append(cancel)
        calls.append(job_id)
        emit(StartedEvent(job_id))
        if len(calls) == 1:
            emit(ProgressEvent(job_id, 40, 100, 512, 10, 1, 2))
            assert cancel.wait(4)
            return CANCELLED
        emit(StageEvent(job_id, Stage.POSTPROCESSING))
        return SUCCESS

    engine.download.side_effect = run
    controller.job_changed.connect(lambda job: changes.append((job.job_id, job.state)))
    first, middle, last = [
        controller.enqueue(DownloadRequest((URL,), tmp_path / str(i))) for i in range(3)
    ]
    wait_for(lambda: controller.jobs[first].progress is not None)
    assert controller.jobs[middle].state is JobState.QUEUED
    assert controller.jobs[first].progress.speed_bps == 512
    controller.cancel(middle)
    controller.cancel(first)
    assert tokens[0].is_set()  # No event-loop turn needed.
    wait_for(lambda: not controller.busy)
    assert calls == [first, last]
    assert tokens[1] is not tokens[0] and not tokens[1].is_set()
    assert [job.state for job in controller.jobs.values()] == [
        JobState.CANCELLED, JobState.CANCELLED, JobState.COMPLETED,
    ]
    assert [state for key, state in changes if key == last] == [
        JobState.QUEUED, JobState.DOWNLOADING, JobState.POSTPROCESSING, JobState.COMPLETED,
    ]


@pytest.mark.parametrize("outcome", ["failure", "exception", "partial"])
def test_errors_do_not_stall_next_job(controller, engine, tmp_path, outcome):
    error = DownloadError(ErrorCode.DOWNLOAD_FAILED, "Skipped", 1)
    problem = {
        "failure": DownloadResult(DownloadStatus.FAILED, 1, error),
        "exception": OSError("Unable to launch"),
        "partial": DownloadResult(DownloadStatus.PARTIAL, 1, error),
    }[outcome]
    engine.download.side_effect = [problem, SUCCESS]
    first, second = [controller.enqueue(DownloadRequest((URL,), tmp_path)) for _ in range(2)]
    wait_for(lambda: not controller.busy)
    job = controller.jobs[first]
    assert job.state is (JobState.PARTIAL if outcome == "partial" else JobState.FAILED)
    assert job.error.message == ("Unable to launch" if outcome == "exception" else "Skipped")
    assert controller.jobs[second].state is JobState.COMPLETED


def test_cancel_inspection_before_context_returns(controller, engine):
    entered = threading.Event()

    def inspect(url, *, cancel, **kwargs):
        entered.set()
        if cancel.wait(4):
            raise Cancelled
        raise AssertionError("inspection was not cancelled")

    engine.inspect.side_effect = inspect
    job_id = controller.inspect(URL)
    wait_for(entered.is_set)
    controller.cancel(job_id)
    wait_for(lambda: not controller.busy)
    assert controller.jobs[job_id].state is JobState.CANCELLED
    engine.download.assert_not_called()


def test_cancel_while_waiting_for_browser_reply(controller, engine, tmp_path):
    prompts = []
    controller.cookie_requested.connect(prompts.append)

    def run(request, *, retry_browser, cancel, **kwargs):
        answer = retry_browser(DownloadError(ErrorCode.RATE_LIMITED, "Blocked", retryable=True))
        assert answer is None and cancel.is_set()
        return CANCELLED

    engine.download.side_effect = run
    job_id = controller.enqueue(DownloadRequest((URL,), tmp_path))
    wait_for(lambda: bool(prompts))
    controller.cancel(job_id)
    wait_for(lambda: not controller.busy)
    assert controller.jobs[job_id].state is JobState.CANCELLED
    assert not controller.settings.cookies.browser


def test_remember_browser_only_after_success(controller, engine, tmp_path):
    controller.cookie_requested.connect(lambda prompt: prompt.answer("firefox", remember=True))
    error = DownloadError(ErrorCode.AUTH_REQUIRED, "Sign-in required", retryable=True)

    def run(request, *, retry_browser, **kwargs):
        assert retry_browser(error) == "firefox"
        return SUCCESS if request.targets == (OTHER,) else DownloadResult(DownloadStatus.FAILED, 1, error)

    engine.download.side_effect = run
    controller.enqueue(DownloadRequest((URL,), tmp_path))
    wait_for(lambda: not controller.busy)
    assert not controller.preferences().cookies.browser
    controller.enqueue(DownloadRequest((OTHER,), tmp_path))
    wait_for(lambda: not controller.busy and controller.preferences().cookies.browser == "firefox")
    assert controller.settings.cookies.browser == "firefox"


def test_progress_burst_coalesces_and_flushes_before_stage(controller, engine, tmp_path):
    emitted = threading.Event()
    resume = threading.Event()
    updates = []

    def download(request, *, emit, job_id, **kwargs):
        emit(StartedEvent(job_id))
        for value in range(5000):
            emit(ProgressEvent(job_id, value, 6000, None, None, None, None))
        emitted.set()
        assert resume.wait(5)
        emit(ProgressEvent(job_id, 5500, 6000, None, None, None, None))
        emit(StageEvent(job_id, Stage.POSTPROCESSING))
        return SUCCESS

    engine.download.side_effect = download
    controller.job_changed.connect(lambda job: updates.append(
        (job.state, job.progress.downloaded_bytes if job.progress else None)
    ))
    key = controller.enqueue(DownloadRequest((URL,), tmp_path))
    try:
        # Don't pump Qt until all 5,000 samples have arrived on the worker.
        assert emitted.wait(5)
        wait_for(lambda: controller.jobs[key].progress is not None)
        assert updates == [(JobState.QUEUED, None), (JobState.DOWNLOADING, None), (JobState.DOWNLOADING, 4999)]
    finally:
        resume.set()
    wait_for(lambda: not controller.busy)
    assert updates[-3:] == [
        (JobState.DOWNLOADING, 5500), (JobState.POSTPROCESSING, 5500), (JobState.COMPLETED, 5500),
    ]


def test_clear_on_completion_before_thread_finishes(controller, engine, tmp_path):
    completed = []

    def clear(job):
        if job.result:
            completed.append(job.job_id)
            controller.clear_finished()

    controller.job_changed.connect(clear)
    keys = [controller.enqueue(DownloadRequest((url,), tmp_path)) for url in (URL, OTHER)]
    wait_for(lambda: not controller.busy)
    assert completed == keys and engine.download.call_count == 2
    assert not controller.jobs
